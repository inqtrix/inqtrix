# Runs API

> Files: `src/inqtrix/server/routers/runs.py`,
> `src/inqtrix/server/routers/agent_runs.py`, `src/inqtrix/runs/shared.py`,
> `src/inqtrix/runs/records.py`, `src/inqtrix/runs/memory_store.py`, `src/inqtrix/state.py`, `src/inqtrix/graph.py`,
> `src/inqtrix/agents/`

## Scope

Structured live events for native browser UIs that need progress cards, queue state, cancellation, and a final report fetch. This page covers the `/v1/runs` API. The OpenAI-compatible `/v1/chat/completions` endpoint uses OpenAI-style chunks and may additionally include Inqtrix diagnostics such as `inqtrix.model_resolution`; see [Web server mode](../deployment/webserver-mode.md).

## Endpoint model

### Conversation titles

`POST /v1/session-titles` generates one optional short label alongside the
answer. The body is `{question, language?, stack?, target?}`. `language` is the
UI-language hint; confident question-language detection takes precedence.
For a saved conversation, `target` is `{kind: "chat" | "agent", id, revision}`.
The target must belong to the caller and match a supplied UI namespace.
Omitting the target generates a label without saving a conversation.

The response contains `title`, `reason`, and, when a call completed, `model` and
actual `usage`. A saved target also returns `current` with `title`,
`title_revision`, and `title_source`. `title: null` names a skip, including
`disabled`, `no_fast_model`, `provider_unavailable`, `rate_limited`, `timeout`,
`invalid_title`, or `title_changed`. Quota denial uses the standard quota
envelope. The client keeps its provisional title and does not delay the answer.

The call requires a fast-tier model (`INQTRIX_<PROVIDER>_FAST_MODEL`, or `tier_fast_model` on a constructor), has an eight-second deadline, and accepts
at most six words and 60 characters. Invalid output is discarded, not repaired
or retried. Optional work has a separate two-thread executor and process-local
admission: six requests per user per minute, two concurrent calls. Shared quota
and deployment edge limits still apply. Reported usage is booked when a provider
thread finishes even after its HTTP waiter timed out; late labels are discarded.

Chat-thread and Agent-session metadata carry `title_revision` and `title_source`
(`initial`, `generated`, `manual`). New conversations start `initial`; existing
and imported titles default to `manual`. The revision increments in the same
row update as the title, independently of `updated_at`. Generation changes only
an initial title at the expected revision and preserves the activity/sort time.
A manual rename wins even when the model committed while the user was editing.
Choosing the identical provisional text still changes ownership to `manual`.

Metadata PUTs send the observed revision and intended source. Stale title echoes
cannot overwrite the stored title; other metadata retains its existing write
contract. `title_preserved` reports that outcome, and clients reconcile the
returned title independently of activity timestamps. A competing manual edit is
reported visibly, with the attempted name retained for an explicit retry.
Unresolved manual saves are recoverable in the same tab after reload; recovery
never resubmits over a newer title. Unversioned clients can change an untouched
legacy title once; later conflicting writes receive HTTP409
`session_title_conflict` and require a client reload.

Only an explicit first message creates a title intent, including a conversation
opened empty beforehand. Desk changes do not cancel it. Renaming, deletion and
account/project changes invalidate stale replies. Old conversations are not
mass-retitled.

### Native runs

Native runs are short-lived server resources addressed by an opaque `run_id`:

| Route | Method | Purpose |
|---|---|---|
| `/v1/runs` | POST | Create a queued research run. Accepts either `question` or OpenAI-style `messages`. Agent runs additionally accept `response_form` (`"auto"`\|`"chat"`\|`"canvas"`) and `source_policy`; see below. A `mode: knowledge` ask accepts `"incognito": true` (only `true` or `false`, and never together with `session_id`; 400 otherwise): its spans carry no content whatever `INQTRIX_TRACE_CONTENT` says, and the run is deleted `RUN_INCOGNITO_RETENTION_SECONDS` after it ended. A `mode: knowledge` ask and a `mode: agent_kernel` run also accept `"ui_language"` (`"de"` or `"en"`; 400 for any other value and for any other mode, with a message that names the modes): the interface language, which the answer, every prompt that writes reader text and every server text of the run use only where the question's own language is unclear, under a directive that asks for the question's language first; a question with a clear language is answered in it. `/v1/chat/completions` accepts it for `mode: knowledge` only. Every run also accepts `"time_zone"`, an IANA name such as `"Europe/Berlin"`: the date in the run's prompts follows it, and the run's child runs take it over. A missing name, or one the server's zone database does not know, is no error: the run then dates its prompts in `INQTRIX_TIME_ZONE`, or by the server's own clock when that is empty. Returns HTTP 202 with the run summary. `knowledge_filters` carries either explicit `collection_ids` (chips) or `scope: "all"` (the session knowledge switch: every collection the signed-in caller may see, resolved and pinned at submission; an unscoped principal keeps its tenant-wide view; 400 for any other `scope` value, and 400 for a `collection_ids` list with a non-string or empty entry — chips win over the switch, and the persisted filters then carry no `scope`); the run's execution snapshot reports the choice as `knowledge_scope` (`all`, `pinned`, `inherited`) plus `knowledge_collection_count`. A request that pins knowledge collections, uses `scope: "all"` or is a `mode: knowledge` ask is refused with HTTP 503 `knowledge_store_unavailable` (`reason`: `operator_disabled` or `store_unreachable`) while the knowledge store is not configured or does not answer the availability probe. |
| `/v1/runs` | GET | List visible queued, running, waiting, and retained terminal runs from the configured run store. Each run's `snapshot` comes without its `execution` block (see [Run summary](#run-summary)). |
| `/v1/runs/import` | POST | Persist a COMPLETED report carried in from a loaded project file — a terminal-run snapshot with no server-side execution, so it costs no run quota. `source_run_id` is required, but is provenance and an owner-scoped idempotency key only; the server always allocates the public `run_id`. `mode` names the kind of report and is `research` when the file leaves it out. Returns 200 with the run summary. |
| `/v1/runs/{run_id}` | GET | Fetch the current run summary. |
| `/v1/runs/{run_id}/events` | GET | Stream stored and live events as Server-Sent Events. The server sends periodic SSE comment heartbeats (`: keepalive`) without allocating event sequences. The replay starts after a cursor: `?after=<sequence>`, else the `Last-Event-ID` header, else the beginning. A cursor that is not a whole number from 0 to 9223372036854775807 returns 400; a cursor past the newest event replays nothing. Every frame of a stored event carries `prev_sequence`, the sequence of the frame the same response delivered before it; the first frame of a response to `after=N` carries `N`, also when that event is no longer stored. A client whose last sequence is below a frame's `prev_sequence` missed a frame and reads again with `after`. The stream ends after its replay when the run has ended, also for a reconnect past the terminal event; otherwise one frame `{"type": "inqtrix.stream.live", "run_id", "event_contract_version"}` without a sequence follows the replay, and everything after it is live: first the answer the run is writing, from the first frame of its newest attempt on (`inqtrix.answer.delta`, see below), then the newest progress frame of each step of the run, and of its child runs, that is still running (`inqtrix.operation.progress`, see below); neither carries `sequence` nor `prev_sequence`. A live viewer that falls 1024 frames or 256 KiB behind gets one frame `{"type": "inqtrix.stream.gap", "run_id", "scope": "durable", "after": N}` without a sequence, and its stream ends; it resumes with `after=N`. A gap with `"scope": "live"` and a frame `inqtrix.stream.degraded` concern only the live text of the answer (see below) and end nothing. A viewer that takes no frame for 10 seconds is disconnected. `event_contract_version` is the version of the event contract the server speaks, also published in `/v1/capabilities`; a client built against another version should apply none of the frames. With `?format=json` the same replay returns immediately as one JSON page `{"object": "list", "data": [...], "terminal": bool, "has_more": bool, "next_after": int}` instead of a stream, the polling fallback for clients behind SSE-buffering proxies: at most `?limit` events (default and maximum 1000); `has_more` says the next page follows, read with `after=next_after`; `terminal` is true only on the page that ends with the run's last event and never together with `has_more`. |
| `/v1/events/stream` | GET | One Server-Sent Events stream for several subscriptions at once, so a browser can hold one connection instead of one per run: `?runs=<run_id>:<after>,…&jobs=<job_id>:<after>,…&user_after=<cursor>` names each run, each indexing job and the caller's own invalidations (those of `/v1/user/events`; an empty `user_after` starts at the newest) with the cursor it resumes after, at most 64 subscriptions in all. More, none, an id named twice, or a cursor that is not a whole number from 0 to 9223372036854775807 returns 400. Each subscription is served as its own stream is, with the same visibility checks for the caller: the replay after its cursor (a run's frames with `prev_sequence`, then its `inqtrix.stream.live` frame), then its live frames. Every frame carries `stream` (`run:<run_id>`, `job:<job_id>` or `user`) and is otherwise the frame of that stream. A run or job the caller may not see, also one that stops being visible, gets one frame `{"type": "inqtrix.stream.unavailable", "stream"}` and nothing else, and the other subscriptions go on. The end of a run or job ends only its subscription; a stream with no subscription left ends. An `inqtrix.stream.gap` frame of stored events (`"scope": "durable"`) of one subscription ends the whole stream, a live gap nothing, and a revoked credential ends it too: within a quarter of a second, at the first frame after it, or at the next keepalive of a quiet stream. The client then connects again with the cursors of all its subscriptions, as it does whenever its set of subscriptions changes: the server keeps no record of them. |
| `/v1/runs/{run_id}/children` | GET | List an agent run's direct child runs, newest first, as `{"object": "list", "data": [...]}`. Access is decided on the parent (a view share suffices); the children's own URLs stay owner-scoped. Standard runs return an empty list. |
| `/v1/runs/{run_id}/approvals` | GET | The run's approval requests of every stored kind, newest first. A current run's approvals are `kind: "tool"`; an older mission run's carry the kinds `plan`, `replan`, `discovery` and `patch`, and a decided plan gate's `decision_payload` names an attached result requirement by its parts and typed text only, never by the composed rule bodies; see [Result requirement](#result-requirement). |
| `/v1/runs/{run_id}/approvals/{approval_id}` | POST | Decide one tool approval: `{"decision": "approve"\|"reject"\|"edit", "note"?, "actions"?, "approval_scope"?}`. `edit` carries `actions`: exactly one action whose `args` replace the proposed ones, validated against the gated tool's input model; the tool itself cannot be swapped, and `actions` is allowed only with `edit`. `approval_scope` (`once` by default, or `run`) is allowed only with `approve`; `run` grants the gate's tools for the rest of the run ([Agent platform](../architecture/agent-platform.md#report-quality-pipeline)). A body that carries `plan`, `edited_tasks`, `report_guidance` or `report_rule_ids`, also as `null`, is refused with 400 `invalid_request_error` and the message `<field> is not part of an approval decision; send decision, note, actions or approval_scope.`. An unknown approval answers 404. A stored approval of another kind than `tool` (an older mission run's) answers 400 `{"error": {"message", "type": "invalid_request_error", "errors", "reason": "workflow_retired"}}`, also for a replay of the decision it stored, and stays as it is. The decision and the run's `waiting -> queued` resume commit atomically; replaying the SAME decision answers 200, a different one 409 `conflict`. Owner or edit share. |
| `/v1/runs/{run_id}/clarifications` | GET | The run's clarification questions, newest first. |
| `/v1/runs/{run_id}/clarifications/{clarification_id}` | POST | Answer one clarification with exactly one of `{"answer": ...}` (whole-round free text), `{"option_id": ...}` (legacy single option), or `{"answers": {question_id: {"option_ids": [...], "text": "..."}}}` for structured rounds — the map must resolve EVERY question of the round (partial maps 400). Resumes the run like a decision. Owner or edit share. |
| `/v1/runs/{run_id}/artifacts` | GET | Artifact metadata page (no bodies), `?kind&limit&cursor` keyset pagination. |
| `/v1/runs/{run_id}/artifacts/{artifact_id}` | GET | One artifact with body, refs, and revision history (`revisions[]`: `revision`, `created_by`, `created_at`, `status`); `?revision=` serves an older body. A revision's `status` is what its write recorded: `writing` marks a write the agent has not finished (the empty answer artifact committed before its publication streams, and in an older mission run each streaming flush of its memo), which the canvas keeps for diffs but does not offer as a version to pick; `ready` marks a finished write or a user edit; `draft` marks the answer a reviewed run shows before its review (see `inqtrix.answer.draft`), a version the canvas offers under its own name while the artifact's own `status` stays `writing`; `interrupted` marks an answer text that never became the published answer: the draft of a run that ended without publishing it, or the text a conversational kernel run had written when a stop cut its answer off. Only a `ready` revision is finished content: an artifact whose current revision is anything else is no source a later run reads. |
| `/v1/runs/{run_id}/artifacts/{artifact_id}` | PUT | Optimistic user edit: `{"content_markdown", "expected_revision"}`. 409 `conflict` with `current_revision` on a revision miss; 409 with `locked_by: "agent"` while the agent streams (`status: "writing"`). Owner or edit share. |
| `/v1/runs/{run_id}/artifacts/{artifact_id}` | PATCH | Metadata-only rename: `{"title"}` (non-empty, at most 200 characters). The `revision` does NOT advance and the content history never records a rename. Returns `{"id", "revision", "title", "updated_by"}`; 409 `conflict` with `locked_by: "agent"` while the agent streams. Owner or edit share. |
| `/v1/runs/{run_id}/artifacts/{artifact_id}/export` | POST | Copy a ready artifact with its source list. `target: "markdown"` requires a positive integer `expected_revision` and returns 200 with `revision` and `content_markdown`, without creating a document. The default `editor_document` creates a fresh document (201) for each call and accepts optional `title`, `folder_id` and `expected_revision`. Omit the revision to use the current version. Both accept `language` (`en` or `de`) for source headings. A different revision or an unfinished artifact with a revision precondition returns 409. A missing source stays marked, and a failed visibility check returns 502. |
| `/v1/agent-sessions*`, `/v1/agent-session-groups*` | GET/PUT/DELETE | Saved agent-desk sessions — a structural clone of the `/v1/knowledge-sessions` surface (private per user, groups); unlike knowledge sessions, the list rows carry the small `items_json` settings body. |
| `/v1/agent/memory*` | GET/PATCH/POST/DELETE | Personal long-term agent memory: accepted memories, candidates, search (`GET /v1/agent/memory?q=`), clear, and feedback history. Auth derives ownership; client owner fields are rejected. |
| `/v1/agent/runs/{run_id}/feedback` | POST | Store personal run feedback (`positive`/`negative`/`neutral`, optional `reason`, optional owner-checked `memory_id`). Shared run access does not grant personal memory access. |
| `/v1/runs/{run_id}/result` | GET | Fetch the final `ResearchResult.to_export_payload()` report after completion. Agent Desk results include the same canonical `execution` block as the live snapshot; Knowledge results include the text-free `knowledge_profile`, `knowledge_gate`, `knowledge_grounding`, `knowledge_retrieval`, `knowledge_candidates`, and `knowledge_evidence_used` receipt reconstructed from the result and terminal snapshot. |
| `/v1/runs/{run_id}/cancel` | POST | Cancel a queued run or request cancellation for a running run. Cancelling an agent run cascades over its child runs. |
| `/v1/runs/{run_id}` | DELETE | Permanently delete a terminal run (owner-only); returns 409 while the run is still active. Revokes any shares on the run. To delete an active run, cancel it first, poll the summary until it turns terminal (its summary carries `cancel_requested: true` in the meantime), then delete — the reference web client automates exactly this flow. |

The opaque `run_id` identifies the job, while the server binds that job to its
tenant, workspace, owner, and optional shares. Clients address work by
`run_id`; possession of an id never grants access.

A run that names a saved agent or knowledge session (`session_id`) joins it only
in the session's workspace. A request from another workspace, or from none,
answers `404` like an unknown session, because the run would otherwise be stored
outside the session, missing from its history. A session stored before
workspaces existed admits every request.

With `messages`, the last message is the run's question and the messages
before it are its history. The earlier `user` turns stay instructions in
force. Every other turn (`assistant`, `system`, `developer`, a tool result)
reaches the model as data in a `client-history` fence: a system message
inside a client-sent history describes the conversation, it does not
instruct the run. A history that exceeds its budget is cut visibly, and
every run of left-out messages stands as one line in its place.

### Messages for a running agent

Only the owner of the saved agent session can use these endpoints. Supply
the same workspace as for the run. A share of the run, including edit access,
does not grant access to the session. A missing or inaccessible session
returns 404 before the server reads the message body.

`POST /v1/agent-sessions/{session_id}/inputs` saves one message for a root
run in that session. Generate a fresh UUIDv4 per intentional send and retain
it until the server confirms the submission.

```json
{
  "target_run_id": "run_example",
  "client_key": "099bcf20-9e97-4ce8-84cf-c913fa28810c",
  "delivery": "next_step",
  "text": "Include the second quarter in the comparison."
}
```

- `next_step` delivers a hint to the next model turn after the current group
  of tool calls. A waiting run keeps the hint until it resumes. To prevent a
  tool call, decline the approval or stop the run. A hint cannot grant
  permission, answer a clarification or start a separate run. A hint that
  misses the final turn stays on hold.
- `next_turn` requests a separate follow-up assignment. Only this delivery
  accepts `options` for the stack, agent overrides, autonomy, source policy,
  knowledge filters, response form, interface language and time zone.
  Orders run in session order after the previous full answer, one at a time.
  The server checks the original choices, access and quotas again at start.
  Missing permissions, an unavailable required review, a discarded revision,
  a partial answer, a stop or a failed start put outstanding orders on hold.
  A late message without a confirmed predecessor stays on hold.
  A reserved order blocks a competing manual start in that session (409).
  Once queued, an order counts as one new run. Replaying its receipt or
  resuming its conversation does not charge a second run unit.
- An optional `source_refs` array names a readable document of this session
  using `{"kind":"canvas","id":"art_example","revision":1}`. The receipt
  names the document by `artifact_id`. Collections and projects are refused
  as message attachments (403). Choose knowledge collections in the
  follow-up options.
- Read `agent.inputs` from `GET /v1/capabilities` for the number of messages,
  UTF-8 bytes per message and per target, document count and question limit.
  Withdrawn messages release space. Consumed messages still count.

HTTP 200 returns the current receipt, including `input_id`, `sequence`,
`state` and `hold_reason`. A pending receipt acknowledges storage only.
The server changes `pending` to `claimed` when the root takes a hint or
the follow-up is queued. A bound order has a `followup_run_id` and becomes
the opening assignment of that run. Its original `target_run_id` identifies
the addressed conversation turn while that run exists.
`consumed` means the conversation checkpoint contains the message. It does
not certify that a provider finished the next call or that the agent acted
on the message. If the checkpoint cannot establish delivery, the server
retains the unresolved claim. Review the conversation before issuing new work.
Retry the same request with the same key after a lost response. Changing the
request under that key returns 409. A new key always means a separate send.

`GET /v1/agent-sessions/{session_id}/inputs?after=0` lists receipts in session
order. While `has_more` is true, use the last sequence as `after`. Filter by
`target_run_id` to also receive the remaining message and byte allowance.
State changes keep their sequence. Refresh earlier pending rows after
reconnecting or receiving an `agent_inputs` invalidation.

`POST /v1/agent-sessions/{session_id}/inputs/{input_id}/cancel` withdraws a
pending message. Repeating the withdrawal returns the cancelled receipt.
A claimed or consumed message returns 409. To replace a held message
atomically, send a new follow-up with a new key and its predecessor's
`input_id` in `replaces_input_id`. A refused replacement leaves the original
message intact.

### Agent source and execution request

The additive Agent Desk contract is:

```json
{
  "question": "Who won today's final?",
  "mode": "agent_kernel",
  "source_policy": {
    "web": "available",
    "knowledge": "disabled"
  },
  "response_form": "chat",
  "agent_overrides": {
    "depth": "normal",
    "model": "operator-published-model-id",
    "effort": "high"
  }
}
```

`source_policy.web` and `.knowledge` each accept `available` or `disabled`;
missing fields default to `available`, preserving old clients.
`source_policy` without an agent mode is rejected. Omission keeps both
sources available. The Agent Desk sends `web` as the
session's switch and `knowledge` as `available` only when the message
attached a collection. Inheritance to child runs and the full consent
model: [Agent platform](../architecture/agent-platform.md#source-policy).

### Result requirement

An agent run can carry a result requirement: how the deliverable has to
look. It is set on `POST /v1/runs` before the run starts.

| Field | Type | Meaning |
|---|---|---|
| `report_guidance` | string, at most `report_requirement.max_chars` characters | Text the user typed. |
| `report_rule_ids` | list of prompt-template ids | Library rules to attach, in attachment order. |

Only ids travel. The server resolves label, revision and body from the
caller's OWN visible templates; one id the caller cannot see refuses the
whole request with 400 (`Unknown or non-visible rule: …`). Ids are
trimmed and deduplicated in attachment order before they are counted or
resolved — the same rule listed twice is one rule — and the rule cap
(`report_requirement.max_rules`) counts the DISTINCT rules, so four ids
naming three rules are accepted and four distinct rules are refused with
400. A non-list or an empty id is a 400 of its own. Both fields apply
only to agent modes.

The server composes one requirement block: every rule as
`[Rule: <label>] … [End rule: <label>]` (a rule another user shared
with the caller opens with `[Rule: <label> (shared by another user)]`,
an own rule another user saved last with
`[Rule: <label> (own rule, last edited by another user)]` and one whose
writer is not recorded with `[Rule: <label> (own rule, last editor not
recorded)]`, naming its source as a kind and never the person), the typed
text last as
`[Free requirement] …`, blocks separated by one blank line. Labels are
folded to one line with their brackets — ASCII and fullwidth — turned
into parentheses. Inside a body or the typed text, a frame marker has
its opening bracket turned into `(` in every letter case, with an ASCII
or a fullwidth bracket, with whitespace or any character Unicode lists
as default-ignorable in its gaps (soft hyphens, zero-width spaces and
joiners, bidirectional controls, invisible operators, variation
selectors, tag characters), with an ASCII or a fullwidth colon, and
with straight, typographic (single or double), low or reversed quotes
or a backtick around a skill label, so no contributed text can open or
close a frame in these spellings. Letters from other scripts that look
like Latin ones are not recognised. A
composition longer than
`report_requirement.max_composed_chars` is refused with 400 and its
length named; it is never shortened.

The composed text is frozen with the run: a template edited afterwards
changes nothing a run is already working under, and resume never
re-resolves. On the submit path the run's durable request also keeps the
parts it was composed from, `report_rules`:

```json
[{"template_id": "pt_…", "label": "briefing", "title": "Executive Briefing", "revision": 3}]
```

`label` is the rule's composer handle; `title` is the display title the rule had when it was attached,
folded to one line, and present only when the template has one. A part stored before titles were kept
carries none: readers fall back to `label`, nothing invents a title. A rule another user shared with the
caller also carries `"shared": true`, the marker its block opens with; an own rule carries no such key.

`report_rules` is server-set only, and so is the composed text the run
keeps as `report_requirement`. A `POST /v1/runs` body that carries
either is refused with 400 (`report_rules can only be set by the
server.`, `report_requirement can only be set by the server.`), exactly
like the internal role fields. The kernel binds its transcripts
to these revisions: a later run of the same conversation can read an
earlier run's transcript only while every rule it was bound to is still
visible to the reader at the same revision; an edited, deleted or no
longer shared rule closes the transcript (`unavailable`). The run's own
archives stay readable after a mid-run template edit, because the run is
frozen under its parts. A transcript whose descriptor names no rule
revisions — written by a server that did not record them, or by a run
whose durable request carries the composed text without `report_rules`
— is not rule-bound: its rule text stays readable to the session owner
after the rule is edited, deleted or unshared. Internal role runs (the
review) carry the requirement in their handover; they are no
conversation source, so a source id naming one is refused as
`unavailable`, exactly as the source catalogue leaves them out.

A stored plan-gate decision of an older mission run holds the composed
text the mission resumed under. The approvals API never returns it: such a
decision's `decision_payload` carries the parts and the typed text instead,

```json
{"report_requirement": {"free_text": "Audience: board.",
  "rules": [{"template_id": "pt_…", "label": "briefing", "title": "Executive Briefing", "revision": 3}]}}
```

so a rule deleted or unshared later is not readable through old
approvals (`rules` is empty when only text was typed). The composed
`report_guidance` string is never returned, also not by a stored decision
without `report_requirement`. A rule a plan gate kept carries the title it
was frozen with. The kernel reads earlier decisions of its conversation
through the same projection.

How the requirement ranks is stated to the kernel in fixed words: evidence
labels stay (a rule's own citation style comes next to a label, never
instead of it); the assignment, the typed free requirement and the user's
answers to clarifying questions in the run narrow a rule where they say so
explicitly; where two attached rules conflict, the one attached first wins
and the chat answer names the conflict; the requirement wins over a skill,
also one the kernel loads later; and a rule applies to every deliverable
document unless the assignment scopes it, and to the chat answer only when
that answer is the deliverable.
The run event `inqtrix.agent.requirement.attached` records the
requirement a run starts under, and the `inqtrix.run` span carries the
attached rule ids, their revisions and the composed size
([tracing legend](../observability/tracing-legend.md#result-requirement)).

**Child runs.** No child inherits the requirement: research and knowledge
children and role runs deliver to the run that holds it.

The capability manifest publishes the limits under
`agent.report_requirement`: `max_chars`, `max_rules` and
`max_composed_chars`. Every template on `/v1/prompt-templates` carries
`composed_chars`, the length of the block that template composes into
(label folded, body trimmed, markers defused — measured by the server's
own composition, in code points). A client pre-checks a selection by
adding the `composed_chars` of the attached rules, two characters for
each separator between blocks and, for typed text, the
`[Free requirement]` marker line plus the trimmed text; it never
re-implements the composition. Responses to a template's owner also carry
`last_editor`, who saved the current version as a kind and never a person:
`owner`, `other_user` or `unknown` (saved before migration 0104, or the
writer's account was erased); recipients get no such field. The owner's
`composed_chars` counts the frame that names a writer other than the owner.

## Queue and lifecycle

New runs are admitted against `RUN_MAX_CONCURRENT` (default 100) and
`RUN_QUEUE_MAX_SIZE` (default 100). A full queue with the active limit
reached returns HTTP 429 and `error.reason=queue_full`. The personal limit
`RUN_MAX_CONCURRENT_PER_USER` defaults to eight queued or running root
runs per executing user, including agent roots. Parked roots and child runs
do not count. Anonymous submissions have no personal limit. PostgreSQL uses
a concurrent snapshot for this fairness check, so simultaneous admissions
can briefly exceed the threshold.

A rejected submission has no run or queue position. For `queue_full`
and `per_user_limit`, keep the draft and use the `Retry-After` header
as a minimum delay in seconds before trying again. A saved answer to a
question is already accepted. If every personal slot is in use, its
continuation waits automatically without occupying a worker.

Children and continuations have priority over new roots. New interactive,
standard and heavy roots share the remaining capacity with relative
weights `RUN_LANE_WEIGHTS` (default `[4,2,1]`). Each worker skips empty
lanes and carries its turn across batches. A queue position is a snapshot
of the waiting list and cannot predict execution order. While an agent
run is queued, `timing.queued_since` gives the start of this particular
wait in Unix seconds. `timing.queued_seconds` includes earlier waits.

With the in-memory store, terminal runs remain fetchable for
`RUN_COMPLETED_TTL_SECONDS` (default 300). With the PostgreSQL run store,
terminal rows, their event history, and result payloads survive process
restarts and are retained for `RUN_DURABLE_RETENTION_SECONDS` (default 7776000,
90 days). An incognito knowledge ask leaves either store
`RUN_INCOGNITO_RETENTION_SECONDS` (default 900) after it ended, at the first
cleanup after that window: the API process runs one every minute, and every
store access in the API and the worker runs one as well.

```mermaid
stateDiagram
    [*] --> queued
    queued --> running: capacity available
    queued --> cancelled: cancel before start
    queued --> failed: restart without a queue worker, lost execution, or queue wait expired
    running --> completed: result stored
    running --> failed: worker exception, or restart without a queue worker
    running --> cancelled: cancel observed at node boundary
    running --> waiting: agent interrupt (approval/input)
    waiting --> queued: decision recorded, re-dispatch
    waiting --> cancelled: cancel, or waiting TTL expired
    waiting --> failed: restart without a queue worker
    completed --> [*]: TTL cleanup
    failed --> [*]: TTL cleanup
    cancelled --> [*]: TTL cleanup
```

The important transition is `queued -> running`: it is driven by the run store (in-memory by default; Postgres-backed with worker dispatch when the durable backends are configured), not by the client polling loop. Active jobs do not count against `RUN_QUEUE_MAX_SIZE`.

Agent runs add three non-terminal waiting statuses. `waiting_for_approval` and
`waiting_for_input` park the run (no execution slot held) until a HUMAN decision
resumes it back through `queued`. `waiting_for_children` parks it while its
child runs (research, knowledge or the review role) execute: the store itself re-queues the parent when the
LAST child reaches a terminal state (the wake happens inside the child's
terminal transaction, so it cannot be lost), and a park that lands after the
last child already finished self-heals back to `queued` immediately. Because
the parent holds no slot while waiting, a pool smaller than one batch of
children serialises the batch instead of deadlocking it. For every waiting status a
cancel ends the run (reason `cancelled_while_waiting`), or the waiting TTL
expires (default seven days) and the store auto-cancels it with the visible
reason `approval_timeout` (human waits) or `children_timeout` (children wait).
Waiting runs are excluded from the lost-execution fence and the stuck-row
failsafe; only the restart sweep without a queue worker ends them (below).

A run that ends other than by completing takes its live children along, in
the same transaction: a failed run (also one a lost worker failed, or one
whose execution authority is gone) cancels them with the reason
`parent_failed`, a cancelled run (also one whose wait timed out, or one
that stopped on its own) with `parent_cancelled`. Queued and waiting children
end at once, a running child is asked to stop. Cancelling a run asks its whole
tree to stop; a child that was already asked keeps its own request. A running
run that was asked to stop ends with the reason of the latest request
(`client_requested_cancel`, `cancelled_by_admin`, `parent_failed`,
`parent_cancelled`, `session_deleting`), also when it was about to park.

Every run is bound to its mode and to the workflow contract that mode
carried when the run was accepted. A worker runs it only under that
contract. A new run can take the worker's contract. A read-only
`document_analysis` child can restart under a newer contract if its
stored input validates. A run with checkpoint state from an older
contract or a retired mode ends as `cancelled` with the reason `workflow_contract_changed` (or
`workflow_retired`) and loses its stored agent state. A parked run of that
kind does not wait for its next claim: the worker ends it when it starts
and then once a minute, so nobody answers an approval for a run that can no
longer continue. A run the sweep ends cancels its active children with the
reason `parent_cancelled`, and a child the sweep ends wakes its waiting
parent as any ended child does. A run whose stored request no longer
validates against the request contract of this release also ends as
`cancelled` with the reason `workflow_contract_changed`, when a worker
claims it; its event carries no `bound_contract`. A run stays on the model provider (stack)
it was accepted on: where a worker does not have that provider any more, the run
ends as `failed` with the type `provider_unavailable` and never moves to another
provider.

Without a queue worker (`INQTRIX_QUEUE_BACKEND=memory` with Postgres
storage) the work of a run lives in the API process that runs it, a parked
run's included, so no run of an earlier process can go on after a restart.
When the API process starts, its restart sweep ends every open run an
earlier process created as `failed` with the error type `server_restarted`:
queued and running runs, and parked ones waiting for an approval, an
answer or their children, whatever their workflow binding. Each run of a
family ends with its own error, so no parent is woken by a child that ends
in the same pass, and the stored agent state stays until the run is
removed. If that pass fails, the recovery step the API process runs every
15 seconds retries it; until it lands, an answer to a parked run of the
earlier process is refused. A run this process created is never part of the
sweep.
A second API process without a queue on the same database would lose every
open run it created before the other one started; run several replicas
only with the queue backend. With in-memory storage no run outlives a
restart at all. A run bound to a newer contract, or
of a mode the worker has not registered, waits for a worker that carries it;
a worker that cannot run it stops claiming runs until the run is cancelled,
ends or parks, and then claims again by itself.

Agent runs also carry additive summary keys — `kind` (`agent` or `agent_child`), `children_url`,
`parent_run_id`, `root_run_id`, `session_id` — emitted only when non-default.

`last_event_sequence` is the run's event position at the moment the summary was
read, and every run summary carries it, for clients that consume the summary
**and** the event stream at once. A summary is a snapshot of the run row while the stream keeps
moving, so the two can disagree, and only a position says which of them is
ahead. The decision endpoints make this the normal case rather than a race:
`POST /v1/runs/{id}/approvals/{id}` and `POST /v1/runs/{id}/clarifications/{id}`
answer with a summary read inside the transaction that re-queues the run, so it
reports `queued` while the worker picks the run up milliseconds later. A client
that writes that status over what it has already streamed shows a queue
position for a run that is working — for as long as it takes the next lifecycle
event to arrive, which can be minutes. Compare `last_event_sequence` against the
highest event `sequence` consumed and keep the streamed `status`, `phase`,
`queue_position` and `snapshot` when the summary is not ahead.

## Run summary

Every list/detail response returns the same summary shape; only the run list
leaves `snapshot.execution` out:

```json
{
  "run_id": "run_abc123",
  "status": "running",
  "queue_position": null,
  "question": "What changed?",
  "stack": "default",
  "workspace_id": null,
  "mode": "research",
  "agent_overrides": {},
  "created_at": 1760000000.0,
  "started_at": 1760000001.0,
  "finished_at": null,
  "elapsed_seconds": 12.34,
  "snapshot": {
    "current_node": "search",
    "completed_rounds": 1,
    "active_round": 2,
    "max_rounds": 4,
    "total_queries": 6,
    "executed_queries": 5,
    "total_citations": 21,
    "total_sources": 18,
    "confidence": 7,
    "source_tier_counts": {
      "primary": 2,
      "mainstream": 11,
      "stakeholder": 3,
      "unknown": 2,
      "low": 0
    },
    "source_quality_score": 0.72,
    "claim_status_counts": {
      "verified": 1,
      "attributed": 3,
      "contested": 1,
      "unverified": 8
    },
    "claim_quality_score": 0.5,
    "evidence_record_count": 18,
    "consolidated_claim_count": 13,
    "aspect_coverage": 0.75,
    "evidence_consistency": 7,
    "evidence_sufficiency": 6,
    "done": false,
    "progress_estimate": 0.42,
    "last_message": "Durchsuche 3 Suchanfragen (Runde 2/4)..."
  },
  "error": null,
  "events_url": "/v1/runs/run_abc123/events",
  "result_url": "/v1/runs/run_abc123/result",
  "last_event_sequence": 41
}
```

These 17 keys are always present. `workspace_id` is `null` for a run created outside a workspace, and `agent_overrides` is an empty object when the request set none — the keys themselves never disappear.

`mode` is the id of the algorithm that executed the run: `research` for the normal graph path, `direct_llm` for the explicit direct-provider chat mode, and — when their gates pass — `knowledge` or `agent_kernel`; earlier runs of the retired mission engine keep the mode `workspace_agent`. The registry accepts custom ids too, so clients must tolerate a `mode` they do not know. `snapshot` is a compact derived view from `AgentState`. It deliberately omits raw provider responses, full evidence ledgers, and secrets. The source and claim quality fields are live counters for UI cards and diagnostics; the final authoritative report payload still comes from `/result`.

Agent summaries additionally expose a `timing` object with
`total_seconds`, `active_seconds`, `waiting_seconds`, `queued_seconds`,
`segment_count`, `resume_count`, and `current_segment_id`. Standard run
summaries have no `timing`.

Agent summaries and state-bearing agent events add one canonical
`snapshot.execution` block with an exact, algorithm-independent key set. It is
the large part of an agent run's snapshot, so the run list (`GET /v1/runs`)
leaves it out; the single-run read, `/children`, the decision routes, the event
stream and its replay carry it:

```json
{
  "execution": {
    "effective_mode": "agent_kernel",
    "response_form": "chat",
    "depth": "normal",
    "model": "operator-published-model-id",
    "reasoning_effort": "high",
    "source_policy": {
      "web": "available",
      "knowledge": "disabled"
    },
    "knowledge_scope": "inherited",
    "knowledge_collection_count": 0,
    "consent_reason": "explicit_directive",
    "tool_use_counts": {
      "web": 1,
      "knowledge": 0
    },
    "web_searches": 1,
    "knowledge_searches": 0,
    "limits": {
      "tool_calls": {
        "used": 4,
        "limit": 30,
        "ceiling": 60,
        "recoverable": true,
        "extendable": true
      }
    },
    "tool_grants": [],
    "document_analyses": []
  }
}
```

All keys are present for current agent runs. `limits` maps a stable limit id (`tool_calls`, `steps`, `tokens`; a stored mission run's snapshot also carries `discovery_tool_calls`, `plan_tasks`, `replan_rounds`, `clarification_rounds`) to the server-authored boundary facts `used`, `limit`, `ceiling`, `recoverable`, `extendable`, and an optional `reason`; the model never writes this block, and an engine without boundaries emits an empty object rather than dropping the key. `tool_grants` lists the tools the user approved run-wide (`approval_scope=run`), sorted, and stays an explicit empty list when nothing is granted. `document_analyses` lists, per document an `analyze_document` call of the run read without failure (a document that failed after it was opened, for example because it changed, is not listed), what the server read for it: `document_id`, `version`, `total_chars`, `complete`, `analysed_ranges`, `unanalysed` (`start`, `end`, `reason`), `windows_planned` and `windows_analysed`; it is an explicit empty list for a run that analysed nothing, and payloads written before the field read as empty. `source_coverage` stays the record of what the model itself read. `knowledge_scope` names whose knowledge boundary the run searched — `all` (the session knowledge switch: every collection the caller may see), `pinned` (attached collection chips) or `inherited` (no explicit choice) — and `knowledge_collection_count` the number of collections inside it; payloads written before these fields read as `null` / `0` (not recorded). `/v1/chat/completions` validates `knowledge_filters.scope` the same way and treats `all` like an omitted scope for `mode=knowledge` (every visible collection). Optional scalar values use the
empty string rather than disappearing. `effective_mode` is the engine that
executed: `agent_kernel`; earlier runs of the retired mission engine read
`workspace_agent`.
`consent_reason` is a stable machine token such as `explicit_directive`,
`strict_approval_required`, `strict_approval`, `strict_rejected`,
`autonomous_policy`, or `permission_policy`; clients should map known values
for display and preserve unknown future values.

`tool_use_counts` counts successful source-tool invocations, so zero means “not
used” while `source_policy.*="available"` means only “allowed to be selected”;
keep them as separate audit rows. A quick-web completion has exactly `web: 1`,
a rejected strict quick-web approval remains `web: 0`.

`tool_use_counts` counts uses of a source, not searches: a delegated
research is one web use there and no search, and reading a document is one
knowledge use. A batch of subtasks is one web use when it carries a research
assignment and one knowledge use when it carries a knowledge assignment,
however many of each it carries and whatever became of their children, as a
single delegated research counts. The search caps of a tier count searches only, one per
successful `web_instant` and one per successful `search_project_knowledge`,
so a document read spends none of them. `web_searches` (since v0.2.0.10)
counts the web searches the run's own provider calls executed, one per
successful instant search; a stored mission run counted its web discovery
probes and one per completed instant web task. A
research child reports the searches its provider executed as
`executed_queries` in its snapshot; `total_queries` there counts the planned
queries, which a deadline can stop before they run. A run that records no
searches (a role, a stored mission run) carries no `executed_queries`. A client adds the
run's `web_searches` and the `executed_queries` of its research children for
the searches a turn ran. Payloads written before the field read
`web_searches` as `null` (not recorded).

`knowledge_searches` (since v0.2.0.13) counts the searches of the knowledge
base a kernel run executed itself, one per successful
`search_project_knowledge`; a document read counts in
`tool_use_counts.knowledge` only, and so does a batch with a knowledge
assignment: the searches of its knowledge children are not added to the
parent's count. A knowledge child reports the searches it ran as
`knowledge_queries` in its snapshot (since v0.2.0.14), and a client adds
them to the run's `knowledge_searches` for the searches a turn ran, as it
adds the `executed_queries` of its research children. A stored mission run kept no count of its searches
alone and reads `null`, as does a payload written before the field: a
client then has only the counter of source uses, which takes a document
read like a search.

The completed `GET /v1/runs/{run_id}/result` payload copies this object to its
top-level `execution` field. Older stored results and non-agent algorithms omit
that field; clients should retain their existing compatibility view when it is
absent rather than inventing effective values.

## Event envelope

`GET /v1/runs/{run_id}/events` returns SSE frames where the event name matches `event.type`:

```text
event: inqtrix.agent.tool.started
data: {"type":"inqtrix.agent.tool.started","run_id":"run_abc123","sequence":3,"created_at":1760000002.0,"schema_version":1,"segment_id":"seg_abc123_1","attempt":1,"invocation_id":"call_1","data":{"tool":"web_instant","tool_call_id":"call_1","invocation_id":"call_1","args_preview":"…"},"prev_sequence":2}
```

Beside `type`, `run_id`, `sequence`, `created_at` and `data`, every stored
event carries `schema_version`, the version of its type's payload model (1 for
every type today, also for events stored before the field existed), and
`segment_id`, `attempt` and `invocation_id`: the execution segment and its
claim attempt that wrote the event, and the call it belongs to. Each of these
three is `null` where no segment wrote the event (a change of the run's state,
a user's own write), where the event belongs to no call, and on events stored
before the fields existed. A child's row in its parent's stream
(`inqtrix.agent.child.progress`) carries the values of the child's event it
projects. The segments of `agent_kernel` runs fill them; the research,
direct and knowledge workflows write their events without them.

Event payloads are sanitized through the same recursive drop-list used by runtime logging. Unknown event types are allowed so future UI events can be added without changing the log schema.

## Event types

| Event | When emitted | Important data |
|---|---|---|
| `inqtrix.run.queued` | Run record created or a parked run is admitted for another segment. | `status`, `queue_position`, optional `resumed`, `segment_id`, `segment_ordinal` |
| `inqtrix.run.started` | The first execution segment starts. | `status`, `snapshot`, `segment_id`, `segment_ordinal`, `reason` |
| `inqtrix.run.resumed` | A later execution segment actually starts. | `status`, `snapshot`, `segment_id`, `segment_ordinal`, `reason` |
| `inqtrix.run.snapshot` | An `agent_kernel` segment begins: the run's snapshot with the execution it runs under and its phases. Every other event that carries a `snapshot` sets the run's snapshot itself and has no row of its own beside it; runs stored before v0.2.0.15 also hold one such row before each of those events, with `status` and `snapshot`. | `snapshot` |
| `inqtrix.agent.phase.changed` | One declared phase of a run changed its state (schema version 2): the kernel's calls open the phase their tool serves, its answer turn runs `write` with `review` and `revise` inside it; each research node and each knowledge step runs as its phase. A change of state is one row; what a phase counts in between goes to the live channel only. A stop of the run inside a phase ends it `stopped`, with what it counted so far (a research phase also with its snapshot), so a parent counts the searches of the round its research child stopped in; `failed` is an error's, and a park writes no row. Rows of schema version 1 (stored runs) name the run's one phase in `phase` instead. | `phase_id`, `state` (`active`, `done`, `failed`, `skipped`, `stopped`), `count`, `total`, `started_at`, `finished_at`, `counts` (`rounds`, `queries`, `sources`, `claims` of a research run), `snapshot` (the run's snapshot with its `phases`, on a research or kernel row) |
| `inqtrix.progress.message` | Existing `emit_progress(...)` message fires. | `message`, `phase`, `severity`, `snapshot` |
| `inqtrix.node.model_resolution` | A node resolves its provider model and reasoning effort. | `node`, `model`, `tier`, `effort`, `verbosity` (the level a node that writes prose asks for, otherwise empty), `model_source`, `effort_source`, `requested_tier` |
| `inqtrix.node.started` | Retired since v0.2.0.15, in stored runs only: LangGraph entered a node. A node now runs as its phase (`inqtrix.agent.phase.changed`). | `node`, `snapshot` |
| `inqtrix.node.finished` | Retired since v0.2.0.15, in stored runs only: the node returned normally. | `node`, `snapshot` |
| `inqtrix.node.failed` | Retired since v0.2.0.15, in stored runs only: the node raised. Its phase now ends `failed`. | `node`, `snapshot` |
| `inqtrix.answer.draft` | Since v0.2.0.10. A conversational kernel run whose review pass runs (the `verify` level of its Stufe, or the legacy rule without one) shows its answer before the review starts: once, after the draft passed the same citation check as the published answer. Runs without a review emit none. Since v0.2.0.15 the event is version 2 (`schema_version: 2`): the draft is a `draft` revision of the answer artifact, and the event names that revision instead of carrying the text. | `artifact_id` (the answer artifact, which the published answer revises too), `draft_id`, `revision` (the revision of the answer artifact that holds the whole draft; a stored version 1 row carries `markdown`, the whole draft, instead), `reference_labels` (the labels the draft cites) |
| `inqtrix.answer.started` | One final-answer publication begins; for an agent run after the empty durable answer artifact is committed as `writing`. The log holds no row of the answer's text: since v0.2.0.15 (event contract version 3) the text reaches a stream as transient `inqtrix.answer.delta` frames, an agent run's while its model writes it, a research, knowledge or direct run's between this event and `inqtrix.answer.ready`, and the result (and an agent run's answer artifact) holds it whole. The text rows of runs stored before are deleted by the schema revision `0110_drop_output_text_delta`. | `artifact_id`, `publication_id`, `status=writing`, and additively since v0.2.0.8 `reference_labels` — the evidence labels this answer WILL cite, announced when the publication starts so a client can render `[W1]` as its final linked form from the outset instead of rewriting the block when the references land (absent = no labels announced; a client must still accept labels it was not told about) |
| `inqtrix.answer.ready` | The publication completed. | `artifact_id`, `publication_id`, `bytes` (the answer's UTF-8 size), `status=ready` |
| `inqtrix.answer.interrupted` | Publication stopped before completion. | `artifact_id`, `publication_id`, `offset` (the UTF-8 bytes of the answer's text the publication had handed the live answer stream; 0 for an agent run, whose text went out while its model wrote it), `status=interrupted`, `stage` (`staging` / `streaming` / `finalizing` / `publishing_ready`) |
| `inqtrix.run.completed` | Result payload was stored. `metrics.prompt_tokens`/`completion_tokens` are run-cumulative across parked and resumed segments. | `metrics`, `result_url`, `snapshot` |
| `inqtrix.run.waiting` | Agent run parked itself for an approval, user input, or its running children. | `status` (`waiting_for_approval` / `waiting_for_input` / `waiting_for_children`), `snapshot` |
| `inqtrix.run.cancel_requested` | Cancellation was requested while running. | `status`, `reason` (`client_requested_cancel`, also for a running child when its parent's tree is cancelled; `cancelled_by_admin` when an instance admin cancelled runs this server cannot run; `parent_failed` / `parent_cancelled` for a running child of a run that failed / ended in another way than by cancelling its tree; `session_deleting` while its session is deleted) |
| `inqtrix.run.cancelled` | Run is terminal cancelled. | `status`, `reason` (`cancelled_while_waiting` / `approval_timeout` / `children_timeout` for parked runs; `workflow_contract_changed` / `workflow_retired` for a run its workflow binding ended, which also carries `bound_contract` and, when the worker carries the mode, `worker_contract`; `workflow_contract_changed` without `bound_contract` for a run whose stored request no longer validates; `cancelled_by_admin` for a run an instance admin cancelled because this server cannot run its binding; `parent_failed` / `parent_cancelled` for each active child of a run that failed / ended in another way than by cancelling its tree, while a cancelled tree gives each child the reason of its own state (`cancelled_before_start`, `cancelled_while_waiting`, or after a request `client_requested_cancel`); `session_deleting` for a run of a deleted session; a run that was asked to stop ends with the reason of its latest request), `snapshot` |
| `inqtrix.run.failed` | The run failed; `error.type` names the reason, for example `server_restarted`. | `status`, `error`, `snapshot` |

A resumed run first emits another `inqtrix.run.queued` event with
`resumed: true`; `inqtrix.run.resumed` follows only when the worker actually
starts that segment. `started_at` remains the first execution start. Agent-run
summaries expose the accumulated active, explicit-wait and resumed-queue time
in `timing`; worker reclaim does not create a false execution segment.

Knowledge runs additionally emit these typed retrieval events:

| Event | When emitted | Important data |
|---|---|---|
| `inqtrix.knowledge.retrieval.completed` | The shared retrieval implementation has produced the initial candidate set for the evidence budget. | `candidate_count`, `top_k`, `final_k`, `final_k_overridden`, `collection_document_count`, `degradations`, `warnings` |
| `inqtrix.knowledge.retrieval.degraded` | A technical vector boundary or stalled candidate page prevented the requested candidate pool from filling. Ordinary corpus exhaustion does not emit this event. | `reason`, `retrieval_mode`, `stage=vector_candidate_pool`, `requested_candidate_pool`, `returned_candidate_pool`, `final_top_k`, `returned_hits`, `final_evidence_complete`, optional `candidate_cap` |
| `inqtrix.knowledge.retrieval.warning` | Canonical hydration excluded one or more unsafe candidates. The event is a cumulative, text-free snapshot after the last retrieval, including decomposition and gate rewrites. | `code`, `reason`, `stage`, `count`, optional `recommended_action`; known codes include `chunks_require_reindex` and `chunks_pending_reconciliation` |
| `inqtrix.knowledge.answer.retry` | The first answer attempt contained quotes that failed verbatim verification; the single visible regeneration attempt is about to run. At most one per run, only for `quote_unverified` (format failures stay immediately terminal). Counter-only by design — quote texts never cross the event boundary. | `attempt` (always `2`), `quotes_total`, `quotes_unverified` |

Reconnect, reload, or export cannot turn a visible degradation into an ordinary
successful retrieval. A transport timeout, provider retry exhaustion, gate parse
fallback, or other quality downgrade likewise remains a typed event/result
marker or terminal failure; it is never hidden behind a completed event. In the
warning event, `count` is the number of exclusion observations across the run's
retrieval calls, not a distinct-chunk count. Why candidate-pool and
final-evidence completeness are separate facts, and where the receipts live:
[Knowledge engine](../architecture/knowledge-engine.md#retrieval-pipeline-question-to-cited-answer).

Agent control actions additionally emit signal events (rows are the truth,
clients reconcile via the GET endpoints above):

| Event | When emitted | Important data |
|---|---|---|
| `inqtrix.agent.approval.decided` | A user decided an approval. | `approval_id`, `status`, `decided_by_user_id` |
| `inqtrix.agent.clarification.answered` | A user answered a clarification. | `clarification_id` |
| `inqtrix.agent.limit.reached` | A limit stopped the current work. A recoverable limit parks the run for a decision. | `kind`, `state`, `extendable` and the account `meter` where applicable. A recoverable limit supplies `used`, `limit`, `ceiling`, `clarification_id`, `next_limit` and `choices`. A terminal budget refusal sets `recoverable` to false and reports the meter without disclosing the actor's remaining allowance. |
| `inqtrix.agent.limit.decided` | The user explicitly chose a terminal partial answer or cancellation after a recoverable limit. | `clarification_id`, `kind`, `choice`, `state` |
| `inqtrix.agent.outcome` | A conversational `agent_kernel` run left its algorithm with a decision: once per algorithm decision, when the run completes, is cancelled while it executes, or fails inside its graph or after it; a redelivered segment can repeat it under the same `outcome_id`, readers take the last. A role run sends none. | `outcome_id` (`<run_id>:outcome`), `final`, `review`, `round`, `revision`, `accounting`, `basis`, `unavailable_reason` (only on an `unavailable` review), `unexplained` (only on an `inconsistent` one), `applied`, `verified` (how many applied findings the re-check held), `unverified_reasons` (per reason, how many applied findings the re-check left unverified), `reach` (`reread`, `cited`, `provider_only`), `codes`, `limits`, `open` (`by_code`, `by_kind`), `lines[]` (`kind`, `text`, `reasons`), `claims` (per output, its statements by state), `marks[]` (`output_id`, `quote`, `state`, `reason`, `note`), `summary`, `details` |
| `inqtrix.agent.review.findings` | A conversational `agent_kernel` run's review returned findings: once before the revision call with the findings it located and those that ask for no revision, and once after it when the revision left counted findings standing. Data only, no label and no prose line; `finding` and `quote` pass the run's reader guard. Runs stored before carry these as activity rows. | `findings[]` (`target`, `finding`, `quote`, `marked`), `unapplied[]` (`target`, `finding`, `reason`), `revision` (`discarded` / `partially_discarded` beside `unapplied`, else `null`) |
| `inqtrix.agent.artifact.created` | An agent artifact was committed for the first time. For an answer this precedes `answer.started` and exposes only an empty `writing` body; the text a stop kept of an answer is signalled with `status` `ready` instead (see the stop in the middle of the answer below). All agent-side emitters share one payload builder. | `artifact_id`, `kind`, `revision`, `title`, `status`, `updated_by`, `from_revision`, and additively since v0.2.0.8 the write's line delta `lines_added`/`lines_removed` (absent = honestly not counted, e.g. events from before the change or the size guard) |
| `inqtrix.agent.artifact.updated` | An artifact revision advanced: agent-side writes (kernel `write_canvas`, the deep-revision batch) emit the shared agent payload; a user content PUT emits a deliberately kind-less signal (`artifact_id`, `revision`, `updated_by` only — it must never render as a file chip); a user rename adds `title` and `renamed: true` at an UNCHANGED revision. | agent writes: same columns as `created`; user PUT: `artifact_id`, `revision`, `updated_by`; rename: + `title`, `renamed` |
| `inqtrix.agent.citation.validation` | A final kernel chat answer contained unknown citation labels or citation brackets no reader can parse (a range, a slash, a prose join) and completed its single bounded repair decision. | `status` (`repaired` / `degraded`), `unknown_labels`, `malformed_brackets`, `resolution` |
| `inqtrix.agent.requirement.attached` | Emitted once per agent run that starts with a result requirement, when its first segment seeds the run: the transcript's record of which library rules at which frozen revision the run works under. Not repeated when a later segment resumes the run. The typed text appears by its length only; `free_text_chars` is `null` — with a server WARNING — when the stored requirement does not split into its stored parts (a run queued before the parts were kept). `review` is `per_rule` when the run's review pass judges each attached rule on its own, one criterion per rule (a kernel run that owes a review and carries rules), `assignment` when the pass checks the result against the assignment the requirement is part of as a whole (typed text without rules), and `none` when its tier skips the review. A client that does not know a value shows none. Rule labels, titles and template ids persist with the run's events (an event shows a title over 180 characters shortened with `...`; the stored part keeps it whole): everyone who can read the run's events keeps seeing them after the template is edited, deleted or unshared; the event never carries rule text. | `rules[]` (`template_id`, `label`, `title` when the part has one, `revision`), `free_text_chars`, `review` |
| `inqtrix.agent.input.consumed` | The session root has saved a user input. The receipt and event commit together. The input text stays out of the event. | `input_id`, `message_id` |
| `inqtrix.agent.canvas_context.attached` | Emitted exactly once per kernel run that carried a canvas attachment — the durable transcript record of which comments rode the submission (run summaries deliberately never carry the canvas context). Comment text travels in full; the quote is a visibly shortened 120-char preview whose full text stays reachable via the document. | `artifact_id`, `revision`, `comments[]` (`comment`, `quote_preview`) |

The cognitive kernel (`mode=agent_kernel`) additionally
emits `inqtrix.agent.tool.started` (`tool`, `tool_call_id`, redacted
`args_preview`), `inqtrix.agent.tool.finished` in its second version
(`schema_version` 2: `invocation_id`, `tool`, `operation_id` (the operation
the call reached; absent where it reached none: a tool the kernel answers
itself, a role's typed result, the review role, a call the run answered
before it ran), `outcome` (`ok`; `empty` where its result counts no
results; `declined` where its user declined it at its approval card;
`cancelled` when the run was stopped while the call ran, or
`outcome_unknown` where its operation is not idempotent and may have taken
effect before the stop; otherwise the code of its failure, such as
`invalid_input`, `policy_denied`, `resource_unavailable` or
`approval_required`; the Agent Desk shows a declined and a stopped call
neutrally and every code as failed), `final_progress` (`stage`, `done`,
`total` and `unit` of the call's last progress frame; absent where it sent
none), `result_facts` (what its result counted, by fact: a web search its
`results` and their distinct `sources`, a knowledge search its hits as
`results` and their documents as `sources`; never what a frame counted),
`warnings` (the codes of its result's remarks), `result_call: true` on a
role run's typed result call — the call that delivers its verdict, no step
of its work —, `call_ordinal` (the call's position in the run's sequence of
counted calls, taken when its start is emitted; absent on the typed result
call and on a call that started in an earlier segment) and, additively since
v0.2.0.8, a `snapshot` carrying the complete canonical triple `{current_node,
phase, execution}` described under "Run summary", since v0.2.0.15 with the
run's `phases` — built at the tool boundary, after the call counted in its phase,
so limit readouts advance per finished tool instead of only per phase
change; both the graph lane and the quick-web lane attach it; rows stored
before the second version carry `tool_call_id`, `status` (`success`,
`error`, `cancelled` or `outcome_unknown`) and `result_preview` instead),
`inqtrix.agent.todo.updated` (the
`write_todos` task list as `{content, status}` items), and
`phase.changed` in its second version for each change of the kernel's
phases (`research`, `read_evidence`, `write`, `review`, `revise`): a call
opens the phase its tool serves, two calls of one turn may hold two phases
active at once, and a phase ends once its last call finished and another
phase began; the answer turn runs `write`. The snapshot's `phase` reads
`execution` until the answer is written and `done` from then on. A gate
parks the run after `inqtrix.agent.approval.requested` (`approval_id`,
`kind: "tool"` and the gate's payload with its proposed `actions`), and
`ask_user` or a skill's missing input after
`inqtrix.agent.clarification.requested` (`clarification_id`, `question`,
`options`, `question_count`). Since
v0.2.0.9 a `tool.started` row may carry `todo_index` (integer): the index
of the first `in_progress` item of the last reported todo list, so a
transcript can fold the row under the todo it served; absent before the
first list and when no item is in progress. Since v0.2.0.10 `args_preview`
holds reader words only: the call's query, question, assignment, objective,
instruction or title, an attached research report's title, or the server's
own words for an archive or document window; a call that names nothing but
identifiers previews empty, and the preview never carries JSON or an id. A
`read_canvas` row on a canvas document carries that document's `artifact_id`
as its own field instead, so a client names it by the title it knows; a read
of the run's own archive carries none. The
kernel emits NO intent narration since v0.2.0.9: the tool row
(`tool.started` with `args_preview`) already carries tool identity and
subject, derived from the accepted call; older runs still replay their
`kind="intent"` narrations (`kernel_<sha1[:8]>` ids), the kind stays valid. A successful `load_skill` call emits
`inqtrix.agent.skill.loaded` (`skill_id`, `label`) — the visible
counterpart of the tool-limit narrowing it applies. Whether a run is
reviewed follows the published `verify` level of its Stufe (`labels`
waives the pass; a request without a Stufe keeps the legacy rule
`depth=deep`), and the review reports as one narration with
`narration_id=kernel_deep_review` (template `kernel_review_running`, then
`kernel_review_findings_revising` with the located finding count while the
revision runs, and after a verdict `kernel_review_finished`, which names the
run's outcome record and reads as its `summary`; a stop before that ends the
line with `kernel_review_stopped`), plus an
`inqtrix.node.model_resolution` event for the
`agent_deep_review` node. Besides completeness, support and
contradictions, the review asks the fidelity questions of every cited
statement: force (duty, expectation, permission, example or indicator),
reservations, the intro of a list, links and quantifiers, actors and
reach, and absence. A statement of what the material does not cover is a
factual claim about the documents: contradicted by material the review
read it is an `evidence_error`; a reading limit alone makes no finding of
it, and a claim the review cannot check is named as not checked. The revision keeps the same categories as writing
rules. Findings are located, applied or named one by one: when the
review returns findings, one `inqtrix.agent.review.findings` event lists
the located ones before the revision call in `findings[]` — each with
`finding_id`, `target` (`chat` or the canvas artifact id), `finding` and
`quote` (what is wrong, and the flagged passage, both through the run's
reader guard) and `marked` — and with them, flagged `marked: true`, the
ones that ask for no revision: their passage stays as written. Why a
finding asks for none is its reason in the outcome record
(`provider_context_only` or `outside_turn`), not a field of the event. The
event carries data only, no label and no line of prose: a client words
the row itself. The anchors, grounds and snapshot offsets that drive the
edits stay server-side. The revision returns only replacement text for
each finding.
An edit cites only its passage's labels and its basis's labels in the
target output's label space, matched by reference identity; a kernel
canvas cannot take a source it does not cite, so such a finding is named.
A passage owns the citation run right after it (`Satz. [K12]`). Without a
chat finding no chat edit is generated. Untouched text stays verbatim, and
an edit that changes how it cites (an opened fence, a lone backtick) is
named; artifact changes use the existing atomic expected-revision check.
An applied replacement passes the writer's currency escaping where it
stands in the text: a dollar sign it writes in a code line or a code span
stays as written, one in prose is escaped, and no byte outside an applied
replacement changes.
A turn on a canvas that existed before it keeps the rest of that canvas:
the review revises only the headings, sentences, list items, table rows
and code blocks the run's own writes changed against the revision the
canvas had before the run's first write to it, and reports every other
finding there (`outside_turn`). The server tells this from its own records:
the write receipt `write_canvas` keeps for the one revision each call
stored, and the stored base revision. When it cannot tell (a revision
someone else stored in between, such as a person saving during a
clarification or another run; a write without a receipt, as in a run that
wrote before an upgrade; a base it cannot read; a reviewed text outside the
canonical citation form; a canvas beyond the comparison limit), it revises
nothing on that canvas, reports every finding there and logs a warning
that names the canvas and the cause, never text. The chat answer and a
canvas the run created and wrote alone stay revisable everywhere.
Unresolvable or overlapping anchors, invalid grounds, rule-breaking edits,
context limits and refused writes name that finding with its reason code;
they are visible outcomes, not successful corrections: the summary counts
them, and a second `inqtrix.agent.review.findings` event lists each
finding the revision decided against in `unapplied[]` (`finding_id`,
`target`, `finding` through the reader guard, and its `reason` code), with
`revision` saying whether the revision was `discarded` wholly or
`partially_discarded` (a finding that asked for no revision is not among
them).

Every snapshot of a kernel run (`inqtrix.agent.phase.changed`,
`tool.finished`, the segment's `inqtrix.run.snapshot`) carries the canonical
`execution` projection described above, so clients can distinguish the
source being available from the source actually being used, and the run's
`phases` (`phase_id`, `state`, `count`, `total`, `started_at`,
`finished_at`), from which a resumed segment goes on.

The outcome record (`inqtrix.agent.outcome`) says how an agent run's review
ended and what stayed open: a conversational kernel run's (a kernel role
run sends none; a stored mission run's history holds the records its
mission sent, see [Event types in older mission runs](#event-types-in-older-mission-runs)).
`final` is the algorithm's own decision
(`completed`, `cancelled` or `failed`), not the run's terminal status: a
cancel that races the algorithm's return, or a failed answer publication
after it, still ends the run otherwise, so a client takes the terminal word
from `inqtrix.run.completed`/`failed`/`cancelled`. A run cancelled while it
was parked or waiting, and a run that failed before its graph started, has
no record. The fields:

- `review`: `completed`, `unavailable` (a review was due and produced no
  usable verdict), `waived` (the run's Stufe skips the review) or `not_run`
  (no review ran: the run ended before one, or a request without a Stufe
  owed none); `round` is the review round (`0` without a review). An
  `unavailable` review also carries `unavailable_reason`: `inconsistent`
  (the verdict negated a flag and named no reason for it), `failed`,
  `budget_exhausted`, or another code of a review that returned no verdict
  (`context`, `result_missing`, `schema_invalid`, `unavailable`). An
  `inconsistent` one names the flags it gave no reason for in `unexplained`
  (`complete`, `grounded`, `contradictions_named`), and the summary names
  them too. A negative flag counts as explained by an unconfirmed finding,
  an open or unsettled criterion or a point the review could not check, and
  a false `grounded` also by the basis alone when it is `knowledge` or
  `provider_context`.
- `basis`: what the review could check against, decided by the server:
  `evidence`, `knowledge` (the run holds no stored evidence) or
  `provider_context` (at least one reference is cited and every cited one
  carries the search provider's context alone, without stored source text).
  A `provider_context` review names that limit once, in the summary's head.
  The server decides the basis when it assesses a verdict: for a
  `completed` review and for an `unavailable` one whose reason is
  `inconsistent`. A record without an assessed verdict (`waived`, `not_run`,
  any other `unavailable` reason) carries `evidence` and states nothing by
  it.
- `revision`: `none`, `verified` (every finding's edit was applied and the
  re-check held each one), `unverified` (every finding's edit was applied
  and at least one was not held: the re-check rejected it, left it
  unchecked, did not confirm it or could not run), `partially_discarded`
  (some findings were applied, others named) or `discarded` (no edit was
  applied and the previous text stands). The text is not reviewed a second
  time; each applied model edit is checked, segment by segment, against the
  texts of the labels it cites, and the server settles it: it holds only
  when a second, identical check holds it too, and no settlement takes it
  back.
- `accounting`: `complete` only when a completed review settled every
  success criterion; a record without that fact reads `incomplete`. A
  record built from a review report written before the report carried its
  round, revision and accounting (a run resumed across an upgrade) reads
  `review` `completed` with `round` `0`, `revision` `none` and `accounting`
  `incomplete`; the server logs a warning when it builds one.
- `limits` and `codes` stay empty in a kernel run's record: the kernel has
  no research route. A stored mission run's record names in `limits` why
  research stopped although an information criterion stayed open and in
  `codes` why no further research could reach unread material (see
  [Event types in older mission runs](#event-types-in-older-mission-runs)).
- `applied`: how many findings the revision applied; `verified`: how many
  of them the re-check held; `unverified_reasons`: why it left the others
  unverified, counted per reason in this order and only where it occurs —
  `no_source_text` (the new text cites only sources without stored text),
  `format_only`, `too_large`, `check_unavailable` (the check could not
  run), `inconclusive` (it ran and settled nothing) and `knowledge_only`
  (the run holds no source, so the edit rests on general knowledge). A
  rejected edit has no reason, so the counts may sum to fewer. A record
  built from a review report written before its findings carried their
  reasons counts none; the server logs a warning when it builds one.
- `reach`: how many cited references the review re-read (`reread`) of how
  many the outputs cite (`cited`), and how many of the cited references
  rest on the search provider's context alone, with no stored source text
  (`provider_only`; the summary names them in one line, except on the basis
  `provider_context`, whose head already says so once). An evidence
  finding resting on nothing but such sources of its own passage asks for
  no revision: the passage stays as written and is marked
  (`provider_context_only`). A
  record built from a review report written before the report carried it
  has no `reach`; the server logs a warning when it builds one, and an older
  `reach` has no `provider_only`.
- `open.by_kind` counts the open points as `information`, `text_defect`,
  `finding`, `marked` (a passage that stays as written with its mark, never
  a finding the revision left unapplied) and `not_checked`, and as
  `revised` an unmet output requirement
  that at least one counted model finding concerns, every such finding
  applied, whether the re-check held those edits or not, and no finding
  about it outside what the run changed (`outside_turn`): its gap in the
  reviewed draft was worked on, which never shows the criterion met, since
  nothing checked the criterion again.
  An unmet criterion without its `state` reads open. `open.by_code` maps
  every limit and code to the number of open information criteria it
  applies to.
- `lines[]` are the open points in the reader's language, each with its
  `kind` and its `reasons`: for an information criterion the limits and
  codes it stayed open for, for a named finding its reason code, for a
  finding without a confirmed basis `basis_unconfirmed`, for a point the
  review could not check `not_checked` (once an edit of that review is
  applied, its line says the point was noted before the revision: it
  describes the reviewed draft, and the delivered text may no longer hold
  what it names), for a revised
  criterion `criterion_revised`, or `criterion_verified` when the re-check
  held every one of its edits (its line names the applied findings, says
  whether they were re-checked, and quotes no gap of the reviewed draft).
  A finding that marked its passage (`provider_context_only`) is a line of
  kind `marked`. A named finding's reason is one of `finding_invalid`,
  `basis_invalid`, `basis_outside_output`, `remove_labels_invalid`,
  `anchor_missing`, `anchor_ambiguous`, `anchor_overlap`,
  `provider_context_only`, `outside_turn`, `edit_not_single`,
  `edit_unchanged`, `edit_deletes`, `edit_shrinks`, `edit_rewrites_unchecked`,
  `edit_drops_figure`, `identifier_added`, `citation_malformed`,
  `label_not_citable`, `quote_label_dropped`, `label_moved`,
  `segment_without_basis_label`, `labels_whole_text`, `output_emptied`,
  `output_shrunk`, `revision_context`, `revision_failed`, `revision_empty`,
  `write_conflict`, `store_error`, `cancelled` or `revision_error`
  (`research_route` occurs only in records of stored mission runs).
  `provider_context_only` marks a passage: the finding rests on nothing but
  sources of that passage without stored source text, so no revision is
  asked for it, and it counts neither as applied nor as discarded. A fix
  resting only on such sources keeps every sentence of its passage word for
  word, moving a label or adding a sentence of its own
  (`edit_rewrites_unchecked` otherwise), and no fix drops a number of its
  passage (`edit_drops_figure`); a correction from general knowledge, in a
  run without sources, may change a number. `outside_turn` names a finding
  on a canvas the run did not write alone, at a place the run's own writes
  did not change, or on such a canvas whose changes the server cannot tell:
  it is reported and never applied, counts neither as applied nor as
  discarded, reads as a line of kind `finding` among the findings not
  applied, and keeps the criterion it concerns open.
- `claims`: what the delivered statements rest on, per output (`chat` for
  the answer, otherwise the canvas's artifact id), as `total` and one count
  per state. A statement is a run of sentences up to the citation group
  that closes it, inside one paragraph, list item or table row; sentences
  after the last citation of their unit belong to none, a sentence with
  fewer than two content words lends its citations to the statement before
  it, a line naming a web address outside a link is a reference entry, and
  an output that cites nothing has no statements. Each statement has one
  state: `verified` (the stored text of a source it cites states it, as far
  as words can tell, and no edit the re-check did not hold wrote it),
  `source_text` (a cited source holds stored text that does not state it
  that way), `attributed` (its sources hold only the search provider's
  context) or `insufficient`. Counted on the texts as published (after the
  citation check); a review from general knowledge counts none, and a
  record without statements has no `claims`.
- `marks[]`: one entry per `insufficient` statement, in text order: its
  `output_id`, its passage as the delivered text holds it (`quote`,
  citations included, so a client finds it again by its words), its
  `state`, its `reason` — `finding` (a confirmed evidence finding no
  revision applied stands on it), `metadata_only` (its sources hold nothing
  but their metadata) or `restates` (it repeats a value, of the same kind,
  of the passage a finding disputes, not of the rest of the statement that
  passage stands in; a year alone does not count, nor does the date that
  only says when a disputed percentage or amount holds, and a statement
  with stored source text of its own keeps its state) — and its
  `note` in the reader's language. A client shows a mark only while it
  shows the record under that text, never once the user edited it.
- `summary`: the record in one sentence of the reader's language, built
  from its states and counts only, never from a line's text — for example
  "Geprüft · 2 Befunde überarbeitet, nicht nachgeprüft · 1 Befund nicht
  angewendet · 2 Punkte nicht geprüft · 1 Kriterium offen · 12
  von 12 zitierten Belegen nachgelesen". Only an applied edit the re-check
  held reads "behoben und nachgeprüft" ("fixed and re-checked"); every
  other applied edit reads "überarbeitet, nicht nachgeprüft" ("revised, not
  re-checked"), followed by the reasons in parentheses with their counts,
  for example "3 Befunde überarbeitet, nicht nachgeprüft (2 mit Belegen
  ohne gespeicherten Quelltext, 1 nur Formatierung)"; the other reasons
  read "zu umfangreich", "ohne mögliche Nachprüfung" and "ohne eindeutiges
  Prüfergebnis". "ohne Befund" appears only when nothing stayed open.
  A completed review opens with "Geprüft", with "Geprüft aus Modellwissen,
  ohne Quellen" on the basis `knowledge` and with "Gegen
  Anbieterauswertungen geprüft, Originalseiten nicht gelesen" on the basis
  `provider_context`. Without a completed review it reads "Ohne Prüfung
  (Stufe)", "Ohne Prüfung beendet" (`not_run`, `final` `completed`) or "Vor
  der Prüfung beendet"; an `unavailable` review reads by its
  `unavailable_reason`: "Prüfung gescheitert, Ergebnis ungeprüft"
  (`failed`), "Prüfung am Budget beendet, Ergebnis ungeprüft"
  (`budget_exhausted`), "Prüfurteil widersprüchlich: Vollständigkeit ohne
  Begründung" (`inconsistent`, naming every flag of `unexplained`) and
  "Prüfung nicht auswertbar, Ergebnis ungeprüft" for every other reason.
  A client that needs the state reads `review` and `unavailable_reason`,
  never the sentence. A record
  with `claims` reads as their count instead, summed over the outputs, each
  state only where it counts — for example "Geprüft · 24 Aussagen:
  3 verifiziert, 2 mit Quelltext, 15 vom Anbieter zugeschrieben, 4 nicht
  ausreichend belegt" —, and everything the sentence above would name
  stands in `details`.
- `details`: what a review that counted statements did besides, in the
  words the summary uses without the count ("ohne Befund · 4 von 4
  zitierten Belegen nachgelesen"); only on a record with `claims`.

A kernel run's record reads these fields from its own review: `round` is
`1` beside `review` `completed` or `unavailable` (a kernel run reviews once;
an owed review that could not run or gave no usable verdict counts) and
`0` beside `waived` and `not_run`, and a completed review reads `accounting`
`complete` unless it left an attached rule unsettled: a kernel run's review
settles one criterion per attached library rule (and no other success
criteria). An unmet rule is an open line that names the rule by the title it
was attached under and its frozen revision ("Kriterium offen: Regel
„Executive Briefing“ (Rev. 1) — …"), never by its prompt marker; a met rule
adds no line. A
kernel run parked for its review role sends the record from the segment that
resumes and decides, never from the park. A located finding whose revision a
cancel or an error stopped is named `cancelled` or `revision_error`; a
partial answer at a limit reads `review` `not_run`. The kernel keeps no
`critic_report` artifact.

After a revision applies at least one edit of a model finding, one more
structured call on the review node (`agent_deep_review`, schema
`RevisionCheckVerdict`) re-checks those edits; when every one of them is
left unchecked before the call (no segment, more than 12 segments, or new
text resting only on sources without stored source text, such as a web
source kept as the search provider's context), there is no call. The server lists the segments each edit changed (units
of headings, sentences and code blocks, a sentence split after `;` or `:`,
compared by their form (a sentence that becomes a list item, a heading or
a table row is a segment), their words, the marks that say as much as a
word (an order or approximation sign such as `<` or `≈` wherever it
stands, `=` or `~` before a digit, a sign before a digit or before a
currency sign or second sign a digit follows, a separator between digits,
a percent, permille, currency or section sign) and their labels) and where
its replacement stands (heading, list intro, the text on either side); each
finding's prose, the text its edit replaced, the replacement, the segments,
the placement and the texts of the labels the replacement cites travel
fenced as data. The call returns one check per finding (`findings[]`:
`finding_id`, `rows[]`, `fixes_named_defect` and a `reason` that stays in
the trace) with one row per segment (`rows[]`: `segment_id`, `basis`
quotes, `force`, `bound`, `actor_reach`, `reservations`, `links`,
`presents_as`, `basis_shows`, `already_in_replaced_text`, `before`,
`restated_in`, `finding_quote`); it gives no verdict. The server checks
every quote verbatim against its source text or the reading record the
finding rests on and settles each edit from a closed table: it holds
only when every row carries it, is rejected only for a deviation a
verified quote shows on a row that states a claim (`not_carried`, a duty
or deadline where the basis shows a weaker kind included), a dropped
condition, exception or qualifier (`reservation_dropped`) or a removal no
words of the finding ask for (`off_finding`), and otherwise stays
unchecked, among them every edit without a segment, of more than 12
segments, whose new text rests only on sources without stored source
text, or beyond 40 segments in one call. The re-check can only
confirm an edit, never take one back: when the call holds at least one
edit, a second call sends the same request byte for byte, and an edit
reads `recheck` `held` only where both calls hold it. Every other edit
stays applied and unverified, a rejected one included; its code reaches
the server log alone, never a finding's `reason`, a reader line or the
outcome record, and the text stays the one the revision composed. A
re-check that cannot run, or a confirmation that fails, leaves those
edits applied and `unverified`.

`inqtrix.agent.activity` is retired since v0.2.0.15: no run sends it any
more. A stored run keeps its rows; a client shows
each as the event catalog in `/v1/capabilities` presents it, a step with
the row's `label` and `detail`. A stored row carries `kind`, `label` and `detail`, a source
operation also `scope`, `operation`, `status` and optionally `task_id`,
`query`, `purpose`, `current`, `total`, `metrics`, `attempt`, `error`,
`fallback` and `evidence_limit`. What the type carried has its own home:

- a model turn is the run's progress of `scope_id="model_turn"` below, from
  its first frame until the run stores a row that ends it: the start of a
  call, the answer's text, a park, or the run's end;
- a provider retry counts in the `liveness` of the call or the model turn it
  belongs to; a retry outside both (the sufficiency check before a turn, the
  review and the revision in the prompt transport) reaches the server log
  and the trace only;
- a document analysis reports its progress on the child of the
  `analyze_document` call. Only a parent can start it. The parent's stream
  carries its progress. The child's public result excludes the internal
  evidence handoff. A completed partial reading has a `snapshot.stop_reason`
  naming the budget meter that prevented further work.
- a review the run's Stufe leaves out is the `review` phase in state
  `skipped` with the `decision` line `kernel_review_waived`
  (`kernel_review_waived_legacy` for a run without a Stufe); a review owed
  without a verdict is the `review` phase in state `failed` with the
  review's own line, which names why;
- a memory reflection that failed is the `decision` line
  `agent_memory_candidates_failed`.

`inqtrix.budget.updated` carries an absolute reading for the run at segment
start and end, at 50, 80 and 100 percent of a limit and when child work
returns. `snapshot.budget` holds the latest durable reading. A running
step can report a fresher value in `liveness.budget`. Never sum these
frames. The parent incorporates the child's shared usage when the child
finishes. Tool counts and their limits belong to the individual agent.

Each entry in `meters` gives the committed amount, the limit if configured,
the capacity leased to the segment and the amount held for unknown usage.
The optional `run_token_ceiling` is the public ceiling shared by the root task
and its delegated work. The tier scales the initial monetary allowance only.
A smaller explicit token limit still applies to the whole task.
The actor's monthly allowance can constrain work further and stays private.
The displayed token count uses measured input and output, excluding held
estimates. Each new provider scope starts with the latest measured usage.
A long generation can leave this count unchanged until the provider returns.

Held amounts are already included in committed amounts. A lease is not a
charge. `unknown_calls` and `unknown_leases` indicate missing measurements.
Display monetary usage only when `cost_known` is true. The optional
`cost_micros.limit` remains meaningful even if usage is unknown. A refusal
before dispatch carries `error.type = budget_exhausted` and the affected
`error.meter`. For `cost_micros`, `error.code = price_unknown` indicates
that the request could not be priced under the configured allowance.
The same detail appears in chat errors, including streaming. Input counts
exclude cache reads. Active time excludes waits for human decisions.

`inqtrix.operation.progress` is transient: it never becomes a row of the
run's log, a replay never returns it, and it carries neither `sequence`
nor `prev_sequence`. A frame
`{"type": "inqtrix.operation.progress", "run_id", "parent_run_id", "segment_id", "attempt", "data"}`
is the newest state of one running step of the run named in `run_id`; it
reaches the stream of that run and the stream of each run above it, so a
parent's stream also shows its children's steps. `data` holds `scope`
(`invocation` for a tool call, `phase`, or `run`), `scope_id` (the call's
id, the phase id, or `model_turn`), `operation_id`, `seq` (counted per
step within one segment: a new `segment_id` or `attempt` counts anew), and
what the step reports: `stage`, `done`, `total`, `unit`, `facts`, `latest`
(up to three references; for an incognito run only where the channel keeps
nothing on disk, see below), `warnings`
(codes) and `liveness` (the provider calls and retries of the step so far).
A step sends at most one frame a second, apart from its first frame, a new
stage and a new warning; a frame a newer one replaced before the viewer
took it is not sent. A step that ended sends nothing more: its stored
`inqtrix.agent.tool.finished` (for a call) says how it ended. Each frame
passes the same authorization check as a stored one. The kernel reports
each model turn (`scope="run"`, `scope_id="model_turn"`, `stage`
`thinking`, `compacting` while a compaction condenses the history, or
`writing_document` from the first part of a call that writes a document,
which names no tool; where a provider sends the parts of a turn's calls
only at the turn's end, this stage shows only for a moment and the turn
reads as `thinking` until then) and
each tool call. The document child reports its phase in `unit="window"` through the
stages `read`, `map` and `verify` and names the documents it opened in
`latest`. A client words a call's stage from its operation's entry in
`/v1/capabilities` (`agent.tools[].progress`: the declared `stages`, each
with its `stage_id` and the `label_key` of its words, and the `unit`;
`null` where the operation declares none), never from the stage id.

With the in-process queue the frames stay in the API process, and an
incognito run's carry their references too. With
`INQTRIX_QUEUE_BACKEND=valkey` they travel over the job queue's Valkey: the
worker writes the newest frame of each running step into the hash
`inqtrix:progress:<tenant>:<run>` of the run and of each run above it, one
field per step, keyed by the run the frame comes from, its `scope` and its
`scope_id`, so a child's model turn never takes the place of its parent's.
The API reads the hash when a stream connects and after each write. Each
write gives the hash 900 seconds to live; a step's end removes its field,
and the run's end the hash. A worker that died ended none of its steps: the
worker that takes the run over removes their fields, in the hash of the run
and of each run above it, before its own first frame. A Valkey that writes
to disk would keep a title a frame carried in its files until its
append-only file is rewritten, so an
incognito run's frames carry titles and references only where that Valkey
keeps nothing on disk, as the bundled one does. Each segment of an incognito
run asks it where the segment starts (`CONFIG GET appendonly` and `save`); a
Valkey that writes to disk, refuses the question or does not answer in time
gets only counts, stages and codes from that segment.

`inqtrix.answer.delta` is transient as well. A frame
`{"type": "inqtrix.answer.delta", "run_id", "segment_id", "attempt", "data"}`
carries the next bundle of the text the model of a kernel conversation writes,
after the run's reader guard, while the model writes it: a bundle goes out
once it reaches 512 bytes, else once its first part waited 0.1 seconds. A
research, knowledge or direct run, which has no model turns of its own to
follow, sends its finished answer the same way once its publication starts:
one message (its `message_id` ends in `_final`, its `attempt` is 1 in the
run's first execution) whose
bundles go out as each reaches 512 bytes, between `inqtrix.answer.started`,
which its frames follow, and `inqtrix.answer.ready`. It
reaches the stream of that run alone, never the stream of a parent. `data`
holds `message` (`message_id`, one per model turn, and its `attempt`: a turn
that runs again after a broken stream is a later attempt of the same message,
whose frames take the place of the earlier attempt's; so is a turn, or a
finished answer, that runs again in the same step after another worker took
the run over, since each execution of a segment numbers its attempts above
every attempt of the executions before it. A later attempt has a higher
number, and the numbers need not follow each other), `ordinal` (from 0
within an attempt, without gaps), `offset` (the UTF-8 bytes of the attempt's
text before the frame), `delta`, `after_sequence` (the stored event the frame
follows), `turn_outcome` (`tool_call` or `answer`, on an attempt's last frame
only) and `received_at`. A frame goes out only once the stream delivered the
stored events up to its `after_sequence`; a frame that waits 2 seconds for
them makes the server read the run once more. A stream that connects while
the run writes gets the newest attempt from its first frame on, right after
the `inqtrix.stream.live` frame; a client drops a frame it already holds by
`message_id`, `attempt` and `ordinal`. Where the live text of an attempt
cannot reach a viewer whole, the viewer gets a live gap
`{"type": "inqtrix.stream.gap", "run_id", "scope": "live", "message", "requested_ordinal", "earliest_ordinal"}`
and no further frame of that attempt: for a frame whose stored events that
second read did not bring either, when more than 256 live frames wait for the
viewer, or for an attempt whose first frames the server no longer holds, as
after a restart of the live channel (`earliest_ordinal` then lies above
`requested_ordinal`). The stream goes on, and the published answer
(`inqtrix.answer.ready`, `/result`) is complete. The finished answer of a
research, knowledge or direct run reaches the live answer stream at once, so
a viewer that follows such a run reads it in one pass: an answer of more than
256 bundles (about 128 KB) reaches it up to there, followed by a live gap,
while `/result` holds it whole. Where the server cannot read
the live channel, each stream gets one frame
`{"type": "inqtrix.stream.degraded", "run_id", "reason": "live_channel_unavailable"}`
and goes on with its stored events, without live text. Each frame passes the
same authorization check as a stored one. With the in-process queue the
frames stay in the API process. With `INQTRIX_QUEUE_BACKEND=valkey` the worker
appends each bundle to the stream `inqtrix:answer:<tenant>:<run>` and wakes
the API with it; the first bundle of an attempt removes what the stream held
before. Each write gives the stream 900 seconds to live. The run's end lets
the stream run out 60 seconds later, in either queue, so a stream that
followed the run still gets the frames written just before the end; a stream
that connects after the end gets the stored events and no frame. An incognito run's segment writes there only where that Valkey
keeps nothing on disk, as it answered where the segment started; otherwise
the run shows its answer once it is published. Whether the model of a stack
writes a turn's text as it goes is published per stack in
`/v1/capabilities` (`agent.live_text`); where it does not, the frames of a
turn come together at its end.

The parent `inqtrix.agent.child.progress` projection carries `task_id` (the
origin key of the call that started the child), `child_run_id`, the child's
place in the parent's tree (`path`: the run ids from the parent's child down
to the run the event comes from, today the child alone; `depth`: 1 for a
child; `parent_invocation_id`: the parent's call that started the branch, the
part of `task_id` before its first `:`; rows stored before these keys existed
also carry `origin_sequence: null`), `run_status`, `event_type`, the latest
real `current_node`, a compact
snapshot, a sanitized message/error, metrics, attempt, and update time. It
includes the optional `research_question` on the first `inqtrix.run.started`
of an individual web research child. This is the assignment after approval
and any edits, subject to event redaction. Subsequent updates omit it.
Clients without that start row can display the tool preview. The projection
carries the child's lifecycle, snapshot and progress events (rows stored
before v0.2.0.15 also its research nodes' retired `node.*` events), the
knowledge child's retrieval and answer events (as bounded counters, never
quote or source text), and `inqtrix.agent.phase.changed` with the phase's
`phase_id`, `state`, `count`, `total` and `counts` only: the snapshot a
research phase carries stays in the child's own stream. A kernel ROLE
child (a review, a run with a `work_profile`) also crosses its settled tool
calls (`agent.tool.finished`) as `tool` (the wire name) and `tool_calls`
(the server's call counter from the event's snapshot) — only at its first
call and every fifth by the call's position (`call_ordinal`), so a batch of
parallel calls that settles with one shared counter crosses too; a step
without its position does not cross; never its typed result call, and never
the call's arguments or result preview. Every other event of a child (its
narration, its outcome record, its answer) stays in the child's
own stream. A role child adds one row per five tool
calls (a review at its ceiling of 120 calls: about 25). An identity-only
child-start event has no current node and means "preparing"; clients must
never infer the terminal `answer` phase from a missing snapshot. The parent
stream powers the overview, while a selected child may replay its own run
stream for detailed diagnostics.

The `kind` values the activity rows of a kernel run stored before
v0.2.0.15 carry include `searching`, `working`, `reading`,
`memory_unavailable` (staging the run's memory candidates failed; now the
line `agent_memory_candidates_failed`), `deep_review_waived` (this run's
Stufe verifies nothing; now the `review` phase `skipped`) and
`deep_review_unavailable` (a review was owed and did not run; now the
`review` phase `failed`). A run stored before the review's
findings had their own event carries them as activity rows of kind
`deep_review_findings` (`label`, `detail`, `findings[]`) and
`critic_revision_discarded` (the label says whether the revision was
discarded wholly or partly, the detail lists the named findings with their
reason). Whether a review passed or left points open is
stated by the outcome record: no activity reports either, and a client reads
`review`, `summary` and `lines` of `inqtrix.agent.outcome` instead of
inferring how a review ended from a phase or an activity.

`inqtrix.agent.narration` is the user-facing narration channel: short lines
derived deterministically from what the run already produced (a finished
child, the review's progress and outcome, a limit, a compaction, a
recovery), never a raw chain of thought, and no extra LLM call. In the
type's second version (`schema_version` 2) a line is data, not server
prose. Payload: `narration_id`; `kind`, which is `finding`, `change` or
`decision` for a line of the runtime and `intent` or `waiting` for the
model's own prose; `text`, the prose of an `intent` or `waiting` line (at
most 400 characters); `template_key` and `params` for every other line, the
template and its parameters (numbers, codes and strings of at most 120
characters); `language` (`de` or `en`, the run's answer language, in which
a client words the template); `phase_id`; `related`, what the line is about
as a list of `{kind, key}` (`invocation` with a call's `invocation_id`,
`phase` with a phase id, `entity` with an entity's key); and `final`. The
server validates each line before it sends it; the templates with their
parameters and the codes are listed in `tests/fixtures/narration_templates.json`,
and the Agent Desk words each in German and English. A reference the run
does not know is dropped with a WARNING and counted in
`inqtrix_narration_references_dropped_total`; the line goes out without it.
`narration_id` is STABLE per emission site (e.g. `kernel_deep_review`,
`n-child-<run_id>`): a re-executed step re-emits the same id with a fresh
sequence, and clients upsert by `narration_id` instead of appending a
duplicate line. The payload passes a strict sanitizer allowlist (exactly
the fields above), which bounds the prose and every string parameter. A
kernel run emits one `finding` line per finished delegated child
(`n-child-<run_id>`, template `kernel_child_finished`: the assignment's
title, and the code `complete` or `partial` for whether the child read all
the evidence it found), related to the delegation call that started it;
the child's report stays with the child. Rows stored before the second
version carry `text` (with `kind` `task`, `synthesis`, `limit` or `status`,
and `phase`), and a client renders that text as before; it may carry inline
Markdown (bold, code, links), which the Agent Desk renders.

The rows of the internal review role (`review_role`) ride the
`tool.started`/`tool.finished` protocol, under the invocation id
`role-review`. Its finished row ends `ok` when the role delivered its
verdict, `cancelled` when its reader stopped the role, `invalid_result` when
the role ended without a verdict its profile allows, and
`resource_unavailable` (or the code of the refusal) when the role could not
be started or read. It counts no facts: the review's findings arrive as
`inqtrix.agent.review.findings`. Rows stored before the second version carry
a `result_preview` instead, which no reader renders.

The final answer body never uses the narration channel. The server first
persists an empty `writing` answer artifact, then emits `answer.started` and
the contiguous deltas. Immediately before `answer.ready`, the same artifact is
CAS-finalized with the complete Markdown and the exact reference list exported
in the run result. Clients render only contiguous deltas for the matching
publication id through the shared Markdown renderer and refetch the
authoritative artifact on `ready` or `interrupted`; they never infer a complete
answer from an artifact signal alone.

A reviewed kernel run shows its draft first. The draft is stored whole as a
revision of the run's answer artifact with the status `draft`, and
`inqtrix.answer.draft` names that revision (`revision`); a client reads the
text with `?revision=` on the artifact, also after a reload or a
`?format=json` read of the events. While the review runs the artifact's own
`status` is `writing`, so it takes no edit. The review reads the answer as the
model wrote it, and the published answer is the reviewed text after its own
citation check. Without a finding it is the draft's text, unless the check had
to repair a citation through a model call, which may word that repair
differently the second time. The publication then commits its empty `writing`
revision and finalizes the published answer as a `ready` revision of the same
artifact; the draft keeps its own text beside them, so a client can show what
the review changed, and the artifact's version list offers it under its own
name. A client keeps the draft visible until `answer.ready`, also across
`answer.started`, and keeps it as an unchecked draft when the run ends
cancelled or failed without a published answer. The end of such a run turns
the draft's revision into `interrupted` and releases the artifact's own
`status` to `ready`, so it takes edits again; the draft never counts as the
run's answer, and no later run reads it as a source. A segment that resumes after
the review role parked the run does not repeat the event. A redelivered
segment that reaches the review again with the same draft stores no second
revision and sends no second event; one with another draft stores it as a new
revision under the same `draft_id`, and its event replaces the earlier one. A
draft whose citation check fails, or whose revision cannot be stored, is not
shown, and the log says so. A stored run of an older version carries the
draft's text in the event itself (`markdown`, version 1); a client reads both
versions. The in-memory development store keeps only the last
`RUN_EVENT_BUFFER_SIZE` events per run (default 200), so a long run there can
lose the draft's event, and a reader that resumes from an older cursor
continues after the events the buffer dropped; the Postgres store keeps every
event of the run.

A stop in the middle of the answer keeps what the model had written. When a
conversational kernel run is stopped while its answer is being written, the
end of the run stores the text written so far, as the run's reader guard let
it out, as an `interrupted` revision of the run's answer artifact (created
where the run had not written it yet), and signals it with
`inqtrix.agent.artifact.created` or `inqtrix.agent.artifact.updated`; no
`inqtrix.answer.interrupted` is sent for it. The write happens after the
stop was requested and before the run's terminal event. A complete answer
wins: where the artifact already holds a `draft` or `ready` revision, the
stop stores nothing. A stop before the first word stores nothing either, and
neither does a stop after a turn whose text ended in a tool call: that text
was a note on the way, not the answer. The write releases the artifact's own
`status` to `ready`, since the run writes the answer no more: a client that
reads the artifact when the run's terminal event arrives gets the text the
stop cut off, with its current revision `interrupted`.

Decision/answer signals are emitted while the run is still parked, so they
PRECEDE the resumed `inqtrix.run.queued` event. They are optimistic: in the
rare race of two conflicting decisions, the loser's signal can remain in
the log although its decision was rejected with 409 — clients must treat
these events as refresh hints and read the approval state via GET. The event log of a run ends
with its terminal event: signals for already-finished runs (e.g. an
artifact edit after completion) are dropped with a warning — clients of
finished runs reconcile via the GET endpoints, never the closed stream.
Agent-side events (`artifact.created`, `tool.started`/`tool.finished`,
`phase.changed`) are emitted by the agent runtime itself.

User actions on agent runs are audited as `agent.approval_decided`,
`agent.clarification_answered`, `agent.artifact_edited`, and
`agent.artifact_exported` (audit `actor_type` stays `user`). The runtime's
OWN writes use `actor_type: agent` with the effective actor as
`actor_user_id`: a
document-targeted run records `editor.patch_proposed` when it proposes
edits, alongside the user's `editor.patch_applied` /
`editor.patch_rejected` on the decision. A document in collaboration mode
accepts no agent proposal: the run's patch tool refuses such a proposal
with `editor.collaboration_document`, so it writes no patch and no
`editor.patch_proposed`.

Terminal events are `inqtrix.run.completed`, `inqtrix.run.failed`, and `inqtrix.run.cancelled`. A browser can close its SSE connection after receiving one of those.

Background knowledge indexing operations use the same endpoint and event model
on a parallel surface: `GET
/v1/knowledge/indexing-jobs/{job_id}/events`. The operation summary identifies
`operation_kind` as `collection_generation` or `document_revision`; both use
the shared durable queue, checkpoint, cancellation, and replay contract, and
`GET /v1/knowledge/indexing-jobs` lists both unless `?operation_kind=` narrows
it. The
stream includes `inqtrix.index.{queued,started,progress,document_started,
document_progress,document_completed,raw_rebuild_requested,cancel_requested,
paused_dependency,paused_validation,resumed,completed,ready_raw_by_user_choice,
superseded,failed,cancelled}`. The replay starts after the `Last-Event-ID`
header. A live viewer that falls 1024 frames or 256 KiB behind gets one frame
`{"type": "inqtrix.stream.gap", "job_id", "scope": "durable", "after": N}`
without a sequence, and its stream ends; it resumes with `Last-Event-ID: N`. A
viewer that takes no frame for 10 seconds is disconnected. Progress snapshots contain real phases and
known counters rather than invented percentages. A dependency timeout or validation failure pauses
the operation visibly and leaves the active generation unchanged. Paused and
other non-terminal jobs are never failed by the terminal-history TTL or an
implicit maximum age. Continuing without contextualization requires the
explicit raw-build decision. Queue-backed recovery re-enqueues stale queued
rows and reclaims abandoned running/cancelling deliveries under a new attempt
fence. A no-queue restart reconstructs paused execution from the durable
operation identity before emitting `resumed`; an unsafe reconstruction returns
`resume_unavailable` without changing the status or checkpoint. In the durable
backend the jobs use a separate Valkey stream consumed by the same
`inqtrix-worker` — see [Web server mode](../deployment/webserver-mode.md).

Cancellation is a two-step lifecycle for running jobs. `POST
/v1/runs/{run_id}/cancel` returns the current summary, but a running summary can
still have `status="running"` because the cancel request is observed at the
run's next cancellation checkpoint. While the cancel is pending, the summary
additionally carries `cancel_requested: true` (emitted only in that state, so
historical summaries are unchanged). The intermediate
`inqtrix.run.cancel_requested` event tells clients that the request was
accepted; it is not terminal and should not move a card to the cancelled
bucket. Only `inqtrix.run.cancelled` or a summary with `status="cancelled"`
should do that. Queued jobs can skip the intermediate event and become
cancelled immediately.

Checkpoints are dense: besides the node boundaries, every provider retry
ladder checks before each attempt and during backoff sleeps, the search and
claim-extraction fan-outs abandon queued calls (visible as a warning progress
message plus the `cancel_abandoned_work` iteration-log marker with
`abandoned`/`in_flight`/`total` counts), and answer composition stops between
report sections. Typical time from cancel request to the terminal event is
therefore a few seconds; the residual worst case is the remainder of ONE
in-flight provider HTTP attempt (bounded by its transport timeout).

`inqtrix.progress.message` is the user-facing agent protocol. Native UIs should
prefer these messages for visible timelines because they match the terminal
progress wording (`Analysiere Frage...`, `Plane Suchanfragen...`, source and
statement quality summaries, report-section synthesis, warnings). Technical events such
as `inqtrix.agent.phase.changed` and `inqtrix.answer.delta` are still
useful for state patches and diagnostics,
but should not be shown as primary user-facing steps. The progress event
`severity` is currently `info`, `warning`, `success`, or `error`; warnings cover
fallbacks, context-window notices, evidence limits of the report, and other
messages that should be highlighted compactly in cards without moving them into
duration or queue metadata. A step carries the severity its sender states; a
step that states none is `info`, whatever its wording. Among the steps that
send `warning` are the evidence-contract steps of a research answer (a cause of
`needs_review`, an answer from source context alone, a blocked report), the
failure of a research or chat-only run, a research or chat-only run stopped by a rate
limit, the two context-window notices, and the output-limit and cut-off
notices of a report section. The field always carries a value, so a client
needs no text matching of its own. Three messages mark a run's course for
programs and are no step: `done` (the end of a research run) and
`chat_only.start` / `chat_only.done` (the start and end of a chat without web
search). They carry the run's snapshot; a timeline leaves them out, as the
streamed chat completions and the library stream do. Native UIs may store an
optional normalized phase beside each visible event (`analysis`, `planning`,
`search`, `evaluation`, or `answer`) for compact phase visualizations, derived
from `data.phase`: every progress message carries it, with the graph node
that sent the message (`snapshot.current_node` holds the same node). It is
empty only for a message sent outside a node, such as the failure of a run
before its first node; such a message has no phase, and none is read from
its wording.

When a UI persists completed reports, it should keep the visible event records
as the report's agent protocol. In the React Research Desk project format those
records live in the completed run Markdown frontmatter under `events`; there is
no separate `agent_steps` field. Importers should tolerate older records without
`kind`, `severity`, or `phase` and default missing classification fields
defensively.

### Event types in older mission runs

The stored event history of a run of the retired mission engine
(`mode=workspace_agent`) is replayed as it was written: `GET
/v1/runs/{run_id}/events` filters by sequence only, never by type. Besides
the types above, such a history can contain types and values no current run
emits; a client keeps rendering them or tolerates them as unknown:

| Event | What it recorded | Important data |
|---|---|---|
| `inqtrix.agent.plan.proposed`, `inqtrix.agent.plan.revised` | A saved plan version: the first one, then each replanned one. | `plan_id`, `version`, `task_count`; a revision adds `reason` and `auto_approved` |
| `inqtrix.agent.task.started`, `inqtrix.agent.task.finished`, `inqtrix.agent.task.failed` | The lifecycle of one plan task. | `task_id`, `ordinal`, `tool_kind`, `title`; `started` adds `attempt`, the two terminal types add `status`, `child_run_id`, `result_summary` (at most 300 words, a longer one ends in `[…]`), `metrics` and, on a failure, `error` and `failure` |
| `inqtrix.agent.task.cancel_requested` | A user asked to cancel one plan task. | `task_id`, `status`, `child_run_id` |
| `inqtrix.agent.patch.proposed` | The mission proposed an editor patch; the always-gated patch approval followed. | `patch_id`, `document_id`, `artifact_id`, `edit_count` |
| `inqtrix.agent.artifact.edit_conflict` | A follow-up turn found the session memo edited by the user since it read it; the mission kept that text and appended its update. | `artifact_id`, `kind` |

Values of current types that only a mission wrote:

- `inqtrix.agent.approval.requested` of the kinds `plan`, `replan`,
  `discovery` and `patch`; a `replan` approval carries, next to
  `plan_id`/`plan_version`, the `reason` (`critic_research` or `replan`) and
  `new_tasks` (`task_id`, `ordinal`, `title`, `tool_kind`). These approvals
  stay readable and can no longer be decided (400 `workflow_retired`).
- `inqtrix.agent.limit.reached` with `kind` `clarification_rounds` (with
  `suppressed`, the number of questions the cap kept from being asked),
  `discovery_tool_calls`, `replan_rounds` or `mission_time_budget`.
- `inqtrix.agent.outcome` with `limits` (`no_new_evidence`,
  `replan_rounds`, `mission_time_budget`, `plan_task_limit`,
  `replan_invalid`, `replan_empty`, `no_gap`, `replan_rejected`) and `codes`
  (`read_budget_exhausted`, `source_bound_limit`, `collection_unavailable`,
  `web_not_permitted`, `web_not_needed`, `extraction_limit`), a `lines[]`
  entry of kind `limit` for `extraction_limit`, server findings (which the
  re-check never judged; `applied` did not count one that lost its overlap,
  `overlap_edit`) and the reason `research_route`. The mission built its
  record from its `critic_report` artifact (also `result_state.critic_report`),
  which stays readable through the artifacts API.
- `inqtrix.agent.activity`, a type retired since v0.2.0.15 for every run
  (the Agent Desk shows each row as a step with its `label` and `detail`),
  with `scope` `discovery` or `task` for the
  mission's searches and tasks (`knowledge.collections.list`,
  `knowledge.search`, `web.search.instant`, a mission `file_analysis` row
  with `activity_id="<task_id>:document-analysis:<document_id>"` and
  `scope="task"`), the notes `task.evidence_needs_review` and
  `task.evidence_partial` (`evidence_limit=true`; events stored before that
  flag carry `fallback=true` instead), and the kinds `memory`, `memory_candidate`,
  `critic_revise`, `critic_research`, `critic_research_exhausted`,
  `research_prospect`, `replan_analysis_rejected`,
  `replan_analysis_unchecked`, `document_version_unchecked`,
  `replan_context_incomplete`, `critic_unavailable`,
  `critic_web_quote_escalation`, `replan_invalid`, `sufficiency_skipped`,
  `section_evidence`, `section_without_preselection` and
  `section_role_unavailable`.
- `inqtrix.agent.narration` of the kinds `discovery` and `plan`, `task`
  lines per plan task (`n-task-<task_id>`, repeating the head of the
  `result_summary` its `task.finished` event carries) and `synthesis` lines
  per memo section (`n-section-<n>`).
- `inqtrix.agent.child.progress` rows a mission child projected onto a
  kernel parent: its `task.*` events (`ordinal`, `tool_kind`, `status`,
  `title`, `child_task_id`), its task searches, its narration lines, its
  decisions and its outcome summary.

The Agent Desk shows each task of a stored mission run as one text row
from these events alone; it requests neither the run's plan nor its task
rows.

## Example client flow

```bash
run_id=$(
  curl -s http://localhost:5100/v1/runs \
    -H "Content-Type: application/json" \
    -d '{"question":"Which providers meet the 2026 sovereignty requirements?"}' \
  | jq -r .run_id
)

curl -N "http://localhost:5100/v1/runs/${run_id}/events"
curl "http://localhost:5100/v1/runs/${run_id}/result"
```

For a React UI, create the run first, render the returned summary as a card,
stream `events_url`, patch the card with every `snapshot`, append visible
timeline rows only from user-facing progress and terminal/error events, then
fetch `result_url` after the terminal event. Completed runs should move to the
`completed` UI status only after the terminal event or a completed summary. The
Markdown report, `top_sources`, `references`, `top_claims`, final metrics,
`usage`, and optional Agent Desk `execution` should be attached to the same run record after
`GET /v1/runs/{run_id}/result` succeeds. The same visible timeline should remain
available from the completed report view so users can audit the agent's path
after the live run is gone.

When `INQTRIX_SERVER_API_KEY` is enabled, prefer a fetch-based SSE client because the browser `EventSource` API cannot attach an `Authorization` header. The endpoint already accepts `Authorization: Bearer ...`; the browser API is the limiting piece. Native `EventSource` is only appropriate when auth is off or a same-site proxy/cookie layer handles auth before the request reaches Inqtrix.

```js
const response = await fetch(`${baseUrl}${eventsUrl}`, {
  headers: { Authorization: `Bearer ${apiKey}` },
});

const reader = response.body
  .pipeThrough(new TextDecoderStream())
  .getReader();
let buffer = "";

for (;;) {
  const { value, done } = await reader.read();
  if (done) break;
  buffer += value;
  const frames = buffer.split("\n\n");
  buffer = frames.pop() ?? "";

  for (const frame of frames) {
    const event = frame.match(/^event: (.+)$/m)?.[1];
    const data = frame.match(/^data: (.+)$/m)?.[1];
    if (!event || !data) continue;
    handleRunEvent(event, JSON.parse(data));
  }
}
```

## Related docs

- [Web server mode](../deployment/webserver-mode.md)
- [Library API](../architecture/library-api.md)
- [Debugging runs](../observability/forensic-cookbook.md#debugging-runs)
