# Build a UI on Inqtrix

## Scope

How to drive Inqtrix from your own client — a custom frontend, a CLI, a
notebook, another service. Covers authenticating, the native run lifecycle
(`/v1/runs*`) with its event stream, the OpenAI-compatible chat endpoint, and
the capability manifest. The bundled Research Desk
([`apps/research-desk/`](../../apps/research-desk)) is itself just a client of
this API — its [`src/api/inqtrixClient.ts`](../../apps/research-desk/src/api/inqtrixClient.ts)
is a complete worked reference.

## Authenticate

Two ways to call the API, depending on the auth mode:

- **Personal access token** (any cookie-session mode) — mint one in Settings →
  Account → Access tokens, then send it as a Bearer header. Best for
  programmatic clients:

  ```bash
  curl -s http://localhost:8080/v1/runs -H "Authorization: Bearer ipat_..."
  ```

  A `Bearer` header routes exclusively to token verification — it never falls
  back to a cookie, so a wrong token fails cleanly.

- **Cookie session** (browser clients) — log in via `/api/auth/login/local`
  or the OIDC redirect; the server sets an HttpOnly session cookie. Send cookies
  with `credentials: 'include'` and, on every unsafe method (POST/PATCH/DELETE),
  echo the CSRF token in the `X-CSRF-Token` header (OWASP signed double-submit).
  Read the token from the `csrf_token` field of `GET /api/auth/session` — that
  is name-independent and is exactly what the bundled SPA uses. (The raw cookie
  is `__Host-inqtrix_csrf` over HTTPS and `inqtrix_csrf` only on
  `http://localhost` dev, so prefer the session payload.)

In `none` mode no auth is required; in `apikey` mode send the one shared Bearer
token.

## Discover what is available

```bash
curl -s http://localhost:8080/health          # liveness, provider readiness, auth_mode
curl -s http://localhost:8080/v1/stacks      # every LLM provider with its models
curl -s http://localhost:8080/v1/capabilities # feature flags (knowledge, files, sharing, …)
```

Gate your UI on `capabilities.features.*` so it degrades visibly when a backend
is off — never assume a feature is present.

## Native run lifecycle (`/v1/runs*`)

A research run is asynchronous: create it, stream its events, fetch the final
result.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/runs` | Create a run; returns a summary with the `run_id`. |
| `GET` | `/v1/runs` | List the caller's runs. |
| `GET` | `/v1/runs/{run_id}` | Run status/summary. |
| `GET` | `/v1/runs/{run_id}/events` | Server-Sent Events stream of progress. |
| `GET` | `/v1/runs/{run_id}/result` | The final `ResearchResult` (markdown + citations). |
| `POST` | `/v1/runs/{run_id}/cancel` | Cancel an in-flight run. |

```bash
# Create (responds 202 with the run summary; the id key is run_id)
RUN=$(curl -s -X POST http://localhost:8080/v1/runs \
  -H "Authorization: Bearer ipat_..." -H 'Content-Type: application/json' \
  -d '{"question":"What changed in EU AI Act enforcement in 2026?"}' | jq -r .run_id)

# Stream progress (SSE; keep the connection open)
curl -s -N http://localhost:8080/v1/runs/$RUN/events -H "Authorization: Bearer ipat_..."

# Fetch the answer when done
curl -s http://localhost:8080/v1/runs/$RUN/result -H "Authorization: Bearer ipat_..."
```

The events stream is `text/event-stream`; each `data:` frame is a JSON event
(planning, search, evaluation, answer, …). Buffering is disabled server-side so
events arrive promptly — if you proxy the API, keep `proxy_buffering off` for
`/v1/`.

## Starting and continuing an agent conversation

The empty conversation places the input above a few suggested questions.
Selecting a suggestion fills the input for editing. In an existing conversation,
focus the input to show its controls. Choose permissions beside the sources,
the model and working tier beside Send, and the optional response form under
Add. Only models that advertise reasoning levels show a depth slider.
Each tick marks a selectable level. Drag to a mark or use Left and Right.
Auto clears the override. Turning reasoning off leaves the agent's working tier
and permissions in effect.

Usage appears in the account menu when metering is enabled. The percentage
belongs to the most constrained limit. Open it for all limits in General settings.

Unsent text and attachments stay with their original conversation in the
current page. After switching conversations, return to that draft or discard
it explicitly. Copy the text before discarding it if the conversation was
removed elsewhere. Reloading the page loses unsent input.

## Following an agent answer

The Agent Desk follows new text while the reader is at the end of the
conversation. Scrolling up or opening the history keeps the reading position.
Scroll back to the bottom or use **Jump to end** to resume following.

A live answer is a draft. The activity line announces changes of task. The
clock and individual text fragments stay silent. A completed answer shows
the available date, time, main model and step count. Open its history for
the recorded steps, settings, working time and time spent waiting for input.
Waiting for one decision while another branch is working counts as work.
Partial answers and review limitations remain visible with the answer.
A document shown on its own carries the review. Beside the same reviewed
answer it keeps its statement marks and shares the answer's review line.
During a run, tools stay in request order. In the finished history, each
tool result takes the position of its recorded completion. Other steps
keep their original sequence. If earlier steps are hidden, the count
describes the loaded portion until the user expands the full history.
Keep the stage and the latest activity under the tool's icon. An instant
web search reports retrieval while it is running. It has no percentage.
Align approval requests and decisions with the other steps. Their labels
carry the meaning even without icons. Keep written replies on the user's side.
A run-wide approval states its scope on the decision. Expand a review to
read each flagged passage or the reason a change was left out.
Use the elapsed time from a finished run for its history. A duration
sampled while the run was active applies only to that point in time.

Transient answer frames can add text without moving the stored event cursor.
A client that follows only the cursor can leave new lines outside the
viewport. Keep wide equations, tables, code and diagrams scrollable inside
their own column. A focused wide equation supports Home and End as well as
horizontal scrolling.

Use paired dollar signs for inline math and double dollar signs on separate
lines for display math. Short inline arithmetic may include spaces between
operands and operators. For currency, prefer an explicit
currency code to avoid ambiguity with math delimiters.

## OpenAI-compatible chat

For a synchronous, drop-in path, `POST /v1/chat/completions` speaks the
OpenAI Chat Completions shape (including `stream: true`), so existing OpenAI
client libraries work by pointing their base URL at Inqtrix. Use this for chat;
use `/v1/runs` for long-running, multi-round research with progress.

## Project namespace

Every signed-in person has one canonical project namespace: the value of
`project_namespace` in `GET /api/auth/session`, which the UI sends as the
`X-Inqtrix-Workspace-Id` header on every call and lists by. It is a UI routing
value, never an access check; shared resources appear in the list endpoints
with their access role whatever the namespace.

- **Writes.** A write that sends the header stores the row in that namespace.
  A write without it, for example from a script with a personal access token,
  stores the row in the caller's canonical namespace, claimed on the first
  such write when the person has never opened the UI. The row then appears in
  that person's UI. In modes `apikey` and `none` there is no person, and rows
  keep no namespace.
- **Reads.** A list with the header returns that namespace; a list without it
  returns the caller's rows across all namespaces, as scripts expect. The one
  exception is the list of upload operations (`GET /v1/uploads`), which always
  returns a single namespace: without the header, the caller's canonical one.

## Related docs

- [Create and manage users](../deployment/create-and-manage-users.md) — minting and revoking PATs.
- [Public API](../architecture/library-api.md) — the typed `ResearchResult` payload that `GET /v1/runs/{run_id}/result` returns.
- [Web server mode](../deployment/webserver-mode.md#endpoints) — the endpoint surface per feature.
- [Runs API](runs-api.md) — the SSE event types you can render.
- [Auth modes](../deployment/auth-modes.md) — how each mode authenticates a request.
