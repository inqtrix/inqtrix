# React UI

> Files: `apps/research-desk/`, `package.json`, `package-lock.json`,
> `src/inqtrix_web_gateway/`, `deploy/docker/Dockerfile.web`

## Scope

`apps/research-desk` is the React frontend for Inqtrix: a separate Vite
application in the repository. It uses HTTP for the FastAPI endpoints and
WebSockets for optional live collaboration. The full Compose stack serves the
bundle through the Python web gateway, which forwards both transports to the
API under the same browser origin.

## Citing and copying answers

Finished answers and canvas documents number sources in order of appearance.
Open the sources under a text to find the original link or the cited passage.
Several locations in one document can share a number. The number belongs to
that answer or document. A later question about an ambiguous number may need
the document or passage to be identified.

Copy the complete answer or use **Copy Markdown** in the canvas or the open
report's menu. A whole copy includes the sources even when the list is folded.
An earlier research report's downloadable file includes metadata that its
clipboard text omits. A selection copies just the selected text or Markdown.
Public links remain links. A project document uses a readable citation instead
of a private reader address. Inaccessible evidence is marked unavailable.

When a concurrent edit reaches the server first, compare your draft with
the saved version. Choose which version to use. A second concurrent change
requires a new comparison. Keep the tab open until your edits are saved.
Finish saving before copying or exporting the document into the editor.

## Shared Markdown rendering

The development fixture at `browser-tests/fixtures/markdown-rendering.html`
uses the same renderer, stylesheet and theme providers as the workspace.
`?sample=readme-architecture&variant=report&theme=dark` selects the exact Mermaid
fence from the repository README. The default sample and `extra=directive`
remain available for rendering and theme-boundary checks. Navigation tests parse
Markdown blocks before checking README anchors and local paths, so code examples
do not count as links or headings.

All Mermaid and table exports (PNG, CSV, source copy) are created locally in the
browser; no Markdown source or rendered content is sent to the server.

Tables preserve natural word widths when the browser sizes their columns;
surrounding prose may wrap anywhere without forcing table labels into individual
letters. Wide tables remain inside a named horizontal scroll region that can
receive keyboard focus. The same wrapping rule applies to chat and report tables.

One renderer serves every surface — chat messages, agent answers and canvas
documents, knowledge answers, the evidence panel, the document diff view and
the file preview. Callers choose only the variant: `chat` renders at the
compact reading scale, `report` at the document scale. The renderer sets the
reading-scale wrapper class itself on a box-less root, so no consumer can
render a different product by forgetting it; the Tiptap editor surface is the
one other place that carries the class because it renders its own document.

Math accepts `$…$` and `$$…$$` directly. A `\[…\]` block that stands on its
own lines and an inline `\(…\)` are normalised to those forms; nothing inside
fenced or inline code is touched, and a `\[` inside a sentence stays the
literal bracket Markdown escapes with — a reference title is never typeset as
an equation.

### Diagrams

A ```` ```mermaid ```` fence renders through Mermaid, but the figure belongs to
the page: node fill and hairline border come from the surface and border
tokens, connectors are body ink at 70 % and one pixel, series colours come from
the eight chart tokens — the ColorBrewer "Dark2" print palette, one palette in
every theme so a figure keeps its colours when copied out — the type scale
follows the surface (13 px chat, 14 px report), and the ground is transparent
in every theme. The promised grammars are `flowchart`, `sequenceDiagram`,
`classDiagram`, `stateDiagram-v2`, `erDiagram`, `gantt`, `pie` and
`xychart-beta`. Other grammars still render but are neither promised nor
styled on purpose.

Data plots follow the discipline of a typeset figure: a 4:3 drawing area of at
most 440 × 330 (like a one-column journal figure, so a lone plot sits in the
column instead of filling it), hairline axes and ticks, the title naming the
series (Mermaid plots have no legend). Figure type is one size, 13 px, a point
below the 14 px body text of both surfaces — and it never scales: plots and
gantt charts, the grammars Mermaid can draw at a given width, are redrawn at
the width the figure actually has (measured, in 40 px steps, never wider than
their natural size), so a label is 13 px alone, in a pair and on a phone. Two
plot fences written directly after each other share one row as paired
sub-figures and wrap under each other on a narrow column; only plots pair up,
diagrams stay stacked. Mermaid plots offer bars and lines only — no legend,
markers, error bars, log axes or second axes. Headings carry the structure of
an answer by size, weight and spacing; the renderer draws no rule beneath them.

Styling escape hatches in the source — `%%{init: …}%%` directives and the
`config`/`theme` keys of a frontmatter — are removed before rendering and the
figure says so; a `title` in the frontmatter stays. A diagram that opens with
its `accTitle` or `accDescr` before the grammar keyword, as answers written
under an earlier prompt do, reaches Mermaid with the keyword first; nothing is
lost, so the figure says nothing about it. A diagram never exceeds its
column: a diagram without a width knob (flowchart, sequence, class, state,
entity-relationship, pie) shrinks with the column down to 70 % of its natural
width and then scrolls horizontally inside the figure, a figure taller than
640 px scrolls vertically, and the enlarge dialog shows the whole picture.
Every rendered SVG
carries `role="img"` and an accessible name — the diagram's `accTitle`, else
the diagram type — and keeps Mermaid's `<desc>` from `accDescr`. The PNG export
paints the theme background because a transparent PNG is unreadable on a dark
viewer.

The stylesheet couples to a small set of Mermaid-internal SVG classes for the
connector ink; that list lives in `mermaidTheme.ts` and the browser sample-set
probe asserts every class still appears after a Mermaid upgrade. The demo
project ships a chat titled "Darstellungsstandard" whose answer exercises every
construct above; the browser fixture `markdown-rendering.html` renders that
same body under both variants, both themes, high contrast and a phone width.

## Editor workspace

The Editor rail view adds local Markdown documents, folders, live rendered
editing, a Markdown source mode, local inline comments, import from completed
research reports, and a persistent assistant composer. Its **Export to Word**
action converts the document Markdown to a styled `.docx` entirely client-side
-- no server round-trip; math degrades to its LaTeX source text and raw HTML is
skipped.

### Export into a Word template

**Export with Word template ...**, below **Export to Word** in the document menu
(`...`), writes the document into a Word file of your own. Your cover, headers,
footers, page setup and styles stay, and the document's text goes where you marked
it. It runs entirely in the browser: the template is read for this one export and
is neither uploaded nor kept, and the server needs no setting for it.

**What you need** is an ordinary Word file, `.docx` or `.dotx`, with a marker typed
where the text belongs. A letterhead or a report template you already use works. To
prepare one in Word:

1. Open that file, or start a new document.
2. Type `{{content}}` in a paragraph of its own where the document's text belongs.
3. Type `{{title}}` and `{{date}}` wherever the title and the date should appear,
   also in the header and the footer.
4. Give the text its look: in the styles pane, change the styles in the table below
   (right-click, **Modify**). Word saves a style in the file only once you changed
   or used it, so a heading you never touched is not in the template yet.
5. Save as **Word Document** (`.docx`) or **Word Template** (`.dotx`).
6. In Inqtrix, open the document in the Editor, open the document menu (`...`),
   choose **Export with Word template ...** and select the file. The finished `.docx`
   downloads, and a bar above the document says if something could not be applied.

A template can look like this:

```text
Header:      Example Ltd, {{title}}
Footer:      Confidential, {{date}}

Cover page:  {{title}}
             Status: {{date}}
             (section or page break)

Main text:   {{content}}

             Annex
             Fixed text of the template stays after the document's text.
```

The three markers:

| Marker | Where it may stand | What it becomes |
| --- | --- | --- |
| `{{content}}` | Once, alone in its own paragraph of the main text | The document's text, in place of that paragraph |
| `{{title}}` | Anywhere, as often as needed, also in headers and footers | The document title, in the formatting of the marker |
| `{{date}}` | Anywhere, as often as needed, also in headers and footers | The date of the export, in the language of the interface |

Without `{{content}}` the text goes to the end of the template and a notice says
so, which makes a plain letterhead work as it is. A `{{content}}` in a header or
footer, a second one, or one beside other text or an image in its paragraph is
refused with a message, because the text would land in the wrong place or the
rest of the paragraph would be lost. `{{...}}` in the document's own text stays
as it is written.

The styles the text takes. They are found by the name Word stores, which is the same
in every language of Word, so a German template works like an English one:

| Markdown | Style in the template | Shown in a German Word | Without that style |
| --- | --- | --- | --- |
| Heading 1 to 6 | `heading 1` to `heading 6` | Überschrift 1 to 6 | The nearest heading that exists, keeping the outline level, with a notice. Without any heading style: bold and larger, with a notice |
| List | `List Paragraph` | Listenabsatz | A plain `List Paragraph` is added |
| Quote | `Quote` | Zitat | Indented |
| Link | `Hyperlink` | Hyperlink | Blue and underlined |
| Table | `Inqtrix Table`, otherwise `Table Grid` | Tabellenraster for `Table Grid` | Horizontal rules, as in the normal export |
| Code block | `Inqtrix Code` | Inqtrix Code | Monospace with a light grey background |

`Inqtrix Table` and `Inqtrix Code` are styles you create yourself under exactly these
names, for example to give tables the design of your organization.

What this export leaves out:

- The template is chosen for each export, not stored per workspace.
- Lists use a neutral bullet and number definition in the template's font, not a
  list scheme of the template.
- File properties such as title and author stay those of the template.
- A table of contents in the template is updated when Word is asked to.
- Images in the Markdown are written as `[alt text]`, as in the normal export.
- `{{title}}` or `{{date}}` in a tracked change, a link or a content control
  inside a paragraph stay visible, and a notice names them. Accepting the change
  or typing the marker outside the control solves it.
- Templates with macros (`.docm`, `.dotm`), files saved as Strict Open XML, files
  with a password and files above 32 MB are refused with a message.

The editor assistant endpoints preserve Markdown as the editing format. Links,
citation labels, URLs, and LaTeX should remain Markdown-compatible across
suggestions. Document diff mode compares the active document against the saved
anchor as Markdown chunks rendered through the shared Markdown renderer; do not
flatten the document to plain text, because that drops headings, links, tables,
and LaTeX in the comparison view.

Editor state is part of the project model, so it survives export/import. Project
export writes editor files under `documents/*.md` with
`kind: inqtrix.editor_document` frontmatter. The Markdown body stays clean; local
comment threads are serialized as metadata so the same file remains usable as
normal Markdown outside Inqtrix.

The editor engine is the free Tiptap core stack: `@tiptap/react`, `@tiptap/core`,
and `@tiptap/pm` for the React and ProseMirror integration, `@tiptap/starter-kit`
plus selected MIT-compatible Tiptap extensions, and `@tiptap/markdown` as the
Markdown import/export bridge through `contentType: "markdown"`. Markdown is
written through `serializeEditorMarkdown` and `serializeEditorJson` (and a
selection quote through `markdownForRange`): they keep citation labels such as
`[K1]` raw, where the bare `editor.getMarkdown()` escapes them to `\[K1\]`,
which every citation reader takes for literal text. Stored and quoted Markdown
therefore goes through these helpers, never through `editor.getMarkdown()`.

Do not add Monaco, Tiptap Pro, Tiptap Cloud, private Tiptap registry packages,
or third-party editor starter kits for this workspace. CodeMirror 6 is the one
deliberate exception already in the tree: it backs the raw-Markdown Source mode
in `apps/research-desk/src/features/editor/MarkdownSourceEditor.tsx` and must
stay scoped to that surface. Tiptap examples may inform interaction patterns,
but Inqtrix owns the compact document toolbar, file tree, comment UI, and
assistant composer. Link handling must keep explicit safe-protocol checks when
`@tiptap/extension-link` is touched.

The live editor is intentionally WYSIWYG-first. Do not add an inline "show the
underlying Markdown tokens for the clicked rich text" interaction unless there is
a dedicated design and implementation pass; Tiptap/ProseMirror does not provide
that behavior natively. Use the Source mode for raw Markdown editing.

## Local production preview

The dev server (`ui:dev`) always runs the development React build, which wraps the
app in `React.StrictMode`. StrictMode double-invokes effects, reducers, and render
functions in development, so some defects are invisible under `ui:dev` and surface
only in the production bundle. Verify a change against the production build first.

```bash
npm run ui:prod
```

`ui:prod` builds the bundle and serves it through `vite preview` on `127.0.0.1:4173`.
`ui:preview` alone serves the existing `dist/` without rebuilding it, and a stale
`dist/` is the most common reason a fix appears to have no effect in the preview.
Neither command proxies `/v1` or `/health` -- only the dev server does -- so to
exercise the production bundle against a running backend on one origin, use the
standard packaged Python gateway under *Same-origin serving without Node*.

## Runtime API boundary

The React app uses the native run API rather than treating research runs as
chat messages: it creates a run, streams its structured events, and fetches the
result payload instead of posting chat turns.

The complete catalogue of routes the server exposes is in
[`webserver-mode.md`](webserver-mode.md); the run lifecycle a client has to
follow is in [`docs/extending/ui.md`](../extending/ui.md).

### Agent Desk composer and routing

The composer keeps rules, document references, edit targets and skills in the
text where you select them. Collection chips above the text limit the scope
of project knowledge.

- `/web` turns on web access for the session. Use the web button to turn it
  off again. The agent decides when to search.
- `/knowledge` enables all collections you can access. The inline knowledge
  chip shows that the switch is on. Remove it to turn the switch off.
  The crossed-out knowledge icon can enable it again. The session stores
  this choice in `items_json.knowledge_switch`. Selecting collections with
  `@` limits the request to those collections and hides the switch icon.
  If the knowledge store is unavailable, the menu omits `/knowledge` and
  the disabled icon, when shown, explains why.
- Open the working tier menu to inspect the run overview. It identifies
  the active execution or previews the next request. The permission menu
  shows which actions require approval.
- Once a run exists, `snapshot.execution` is authoritative and replaces client
  inference, so “Web available” and “Web used: 1 search” stay distinct rows
  ([`agent-platform.md`](../architecture/agent-platform.md)).

Type `/` at a word boundary to filter commands and available skills.
Use the arrow keys to highlight an entry, Enter or Tab to select it,
and Escape to dismiss the list. Select `/canvas` for a document or
`/chat` for an answer in the conversation. Removing the format chip
restores automatic selection. Use the plus menu or `@` for attachments.

While your agent is working, send a hint for the next model turn or
select `/followup` and add a task. Selection alone sends nothing. Sending
the marked draft requests a separate run after full success and counts
against the run quota when admitted. Removing the chip leaves the text
in place. A clarification accepts an answer in the question card or
the input field. If a question arrives mid-draft, choose explicitly
whether to use that draft as the answer. A tool approval always requires
its own decision. See [session inputs](../extending/runs-api.md) for
delivery, withdrawal and recovery.

The composer reads the available permissions and execution tiers from
`/v1/capabilities`. Choose an available entry in `agent.tiers`. The
composer sends the selected work level as `agent_overrides.tier`.
The execution tier sets the default reasoning effort. You can choose
the model and permissions separately. If the agent kernel is unavailable
(`features.agent_kernel`), the composer displays the server's reason
and blocks submission. See
[Agent platform](../architecture/agent-platform.md).

For the request fields behind `/web` and `/knowledge`, see
[`agent-platform.md`](../architecture/agent-platform.md) and
[`webserver-mode.md`](webserver-mode.md).

The demo manifest publishes the same `capabilities.agent` blocks as a live
server, so source states, slash routes, responsive model trigger, and run
overview can be reviewed without an agent backend; the feature-detection duty
itself is in [`agent-platform.md`](../architecture/agent-platform.md).

The Magic Stick text-improvement control is an explicit review flow, not an
auto-rewrite. The browser sends only the active field text plus its context
(`chat_input` or `prompt_template`) to `/v1/text/improvements`; the server uses
the configured LLM provider without creating a research run, saving a chat
session, or invoking search. The UI must show the returned candidate with
highlighted changes and require accept/reject before replacing the draft.
Editor assistant drafts and inline comment drafts reuse the `chat_input`
context; do not add a parallel endpoint for field-level polishing unless the
server-side rewrite contract itself changes.

Every finished turn ends in one status slot under the question: the live
activity row while the run works, the “Work completed” recap afterwards. The
recap's last line states the conditions the run actually ran under — engine,
permission, Stufe, model, effort, web and knowledge use with the searched
knowledge boundary — read from the accepted run's execution snapshot
(`runSettingsSummary`); nothing there is inferred, so a run without a
snapshot shows only permission and Stufe, and a failed or cancelled turn
carries the same line. The engine is named only where the snapshot reports
the kernel (`effective_mode` `agent_kernel`): a stored run of the retired
mission engine keeps its line without it. The recap also shows recorded
grants and measured consumption when available. Once the run ends, the
composer previews the next request.

The label above the question and the run recap show the execution tier
recorded when the server accepted the run. Changing the selection for
the next request leaves earlier labels unchanged. If a run has no
recognized tier, the Desk omits the label.

How the run's review ended comes from its outcome record
(`inqtrix.agent.outcome`) and nowhere else: the recap, a line under the chat
answer and a line under the document canvas show the record's `summary`,
with its `lines` behind a disclosure (“What the review left open”). The
desk builds no sentence of its own from the record's counts. Only a review
that ran or was owed and gave no usable verdict (`review` `completed` or
`unavailable`) is shown; a Stufe that waives the review and a run that ended
without one show nothing. A completed agent run whose stream holds no
record, or only a record without a `summary`, reads “No outcome record” in
the recap, and nothing under its answer. The line under the answer and the
line under the canvas describe the text the run delivered: once the user
edited that answer or document, its line disappears and the recap keeps the
summary. A settled delegation of a stored kernel run to the retired mission
engine (`run_deep_mission`) keeps one line under its tool row: how the child
ended and the summary its projected record carries. A completed child
without a record reads “No outcome record”; one that broke off names its
reason and claims no review.

### Agent Desk execution control centre

The Agent Desk shows a run's execution as an overview, not a raw tool log.
The run canvas holds one `run:{runId}` tab per run with the question, the
station track, the status and the live activity line; the transcript carries
the rest:

- The inline work plan is the model's last reported plan. Its marked task is
  static; the separate live activity line follows actual run and tool events.
  A cancelled run does not become complete because every reported todo is done.
- Consecutive retained-evidence reads share a disclosure row. Details use the
  registered source title or search question, with a generic selection label
  for historical id-only previews. Counts describe tool invocations, not source
  quality. Failed reads and unfinished reads remain distinguishable.
- A delegation is one tool row. While its child works, one line under the row
  follows the child's progress (`inqtrix.agent.child.progress` on the parent's
  stream): what it is doing (its phase, or a role child's latest step) and, for
  a research child, its graph node with the section it writes or the number of
  searches its snapshot reports (`total_queries`). No child view opens, and the
  desk subscribes to no separate child event channel.
- The UI never fabricates a percentage or an ETA. Instant search uses an
  indeterminate one-call state, knowledge work may show a known `n/N`, and a
  real research child uses its graph phases.
- Errors, fallbacks, insufficient evidence, partial result summaries, and
  SSE-to-polling degradation stay visible as lines of their own.
- Terminal run hydration replays the existing event page through the live
  reducer, so cancellation or reload does not erase the execution story.
- A stored run of the retired mission engine replays its plan and task events
  as plain transcript lines: the plan's version, and each task's status, result
  and error from its events, with its title from the event (a run stored
  before task events carried titles is named by the task's result line, else by
  its id), with no button, no canvas target and no plan or task request. Its
  approval receipts and phase headings keep their words. Only a tool approval
  or a question opens the tray above the composer; an approval of a kind the
  desk does not know gets a plain receipt.

Failed server discovery retries five seconds after the preceding attempt has
settled, stopping on success or unmount. A visible notice explains recovery;
expanding it shows the request error. An unsupported capability manifest (404)
keeps its compatibility meaning and does not trigger transport retries.
Terminal research overviews use the stored duration; an absent duration is
shown as unknown rather than a fabricated zero.

Agent memo citations follow the artifact/result reference contract in
[`agent-platform.md`](../architecture/agent-platform.md), and the report body
does not duplicate citation chips above the document. Legacy saved artifacts
are repaired by a small Agent-only display adapter; the shared Markdown
renderer remains unchanged.

The report panel derives one explicit mode from the selected run: empty,
queued, running, completed with report, or completed without report -- one
derived value rather than scattered conditions. Transitions between the live
protocol and the completed report keep the panel frame stable and cross-fade
the inner content, rather than remounting the whole right surface abruptly.
The hide/focus actions stay fixed in the top-right header row in all modes;
completed-run tabs (Preview, Evidence, Export, and `Agent steps`) sit below
that row. The step list is a height-bounded internal log that auto-follows the
newest active event, so the right-hand panel does not grow the whole page; the
archived view is static and readable, without live auto-follow or active-step
animation. The event semantics behind the live protocol are in
[Runs API](../extending/runs-api.md).

## Deployment options

The split-origin path serves the built frontend as static files separately from
the API. It is the exception for a static CDN that cannot proxy, not the
default -- the standard runtime is the packaged Python web gateway described
under *Same-origin serving without Node*. The build steps and the
`VITE_INQTRIX_API_BASE_URL` origin rule are in
[`apps/research-desk/README.md`](../../apps/research-desk/README.md).

## Same-origin serving without Node

The Python web gateway is the standard runtime for the built React bundle. It
keeps the browser on one origin and routes `/api/*`, `/v1/*`, `/health`, and
`/collaboration` to FastAPI.

| Situation | Selection |
|---|---|
| Default Compose, Kubernetes, bare-metal Python, or local production-build verification | Packaged Python gateway |
| Your own reverse proxy in front (nginx, Traefik, HAProxy) | Keep the Python gateway; set `INQTRIX_PUBLIC_BASE_URL` ([one rule for scheme and host](auth-modes.md#scheme-behind-a-tls-proxy)) and `INQTRIX_TRUSTED_PROXY_HOPS`; `INQTRIX_EXTERNAL_SCHEME=https` also adds `Strict-Transport-Security` |
| Static CDN that cannot proxy | Split-origin build with `VITE_INQTRIX_API_BASE_URL`; configure backend CORS |

### Standard: packaged Python web gateway

Pod topology:

```text
+----------------------+            +-----------------------+
|  Frontend pod        |            |  Backend pod          |
|  python:3.12-slim    |   /api/*   |  python:3.12-slim     |
|  inqtrix_web_gateway |   /v1/*    |  uvicorn :5100        |
|  dist/ contents      | ---------> |  python -m inqtrix    |
|  HTTP + WebSocket    |  /health   |                       |
|  proxy :8080         |  /collab-  |                       |
|                      |  oration   |                       |
+--------^-------------+            +-----------------------+
         |
       Browser
       (single origin)
```

[`deploy/docker/Dockerfile.web`](../../deploy/docker/Dockerfile.web) produces
one shared Node build stage and two explicit final targets. The default
`web-python` target contains the built SPA, the packaged
`src/inqtrix_web_gateway`, and dependencies projected from the repository's
single `uv.lock` through the `web-gateway` group. Its runtime contains no Node,
npm, uv, nginx, or API/agent dependency graph. It covers cookie login, SSE
streaming, uploads, the instance probe, the collaboration WebSocket, SPA
fallback, MIME handling, cache policy, forwarded-header trust, and sanitized
guest-link logs.

#### Request limits at the web edge

Both edges, the Python gateway and the optional nginx target, apply the same
two limits:

| Limit | Value | Above it |
|---|---|---|
| Request head: the request line and every header, cookies included | 32 KiB, fixed | Either edge may answer 400 (nginx 414 when the request line alone is too long). Up to 32 KiB a head always passes, however its bytes arrive and however its lines are cut; above it the exact point depends on how the bytes arrive (Python) or fill nginx's header buffers. |
| Request body | `INQTRIX_PROXY_MAX_BODY_BYTES`, see the table below | 413, also for a chunked body without a declared length |

The head limit matters for [mode `gateway`](auth-modes.md#what-the-jwt-sub-mode-checks):
the token of the API gateway and all cookies travel in the head together. A proxy
in front of the edge has limits of its own: an ingress controller such as
ingress-nginx allows 8 KiB per header line unless its `large-client-header-buffers`
is raised, so a large token can fail there before it reaches Inqtrix. The Python
gateway always runs uvicorn's h11 parser, which enforces the limit; it does not
switch to httptools when that is installed.

#### Several API replicas

When `INQTRIX_BACKEND_URL` names a host with two or more IPv4 addresses, such as a
Compose service started with `--scale api=2` or a headless Kubernetes Service, the
gateway sends each HTTP request to the next address in turn, as the optional nginx
edge does. A stream stays on the address it started on. The name is looked up in the
background at most every 10 seconds, so a replica joins or leaves within that time.
An address that refuses the connection is skipped for 10 seconds and the same request
goes on to the next one. Nothing is sent twice: once a connection stands, a failure
answers 502.

Nothing changes with a single address, which is the normal case: one Compose replica,
or a Kubernetes Service, which distributes connections itself. The same goes for an
IP address in `INQTRIX_BACKEND_URL`, a name with only IPv6 addresses, and a proxy
set through `HTTP_PROXY`, `HTTPS_PROXY` or `ALL_PROXY` for the backend's scheme,
because such a proxy decides by the name. The collaboration WebSocket always uses the
name.

Several API replicas need the worker profile, because without a worker a run executes
inside the API process that accepted it. Login throttling counts per process; see
[Login rate limiting](production-checklist.md#login-rate-limiting).

#### Container quickstart

Build and run the same image used by Compose and Helm:

```bash
docker build --target web-python \
  -f deploy/docker/Dockerfile.web -t inqtrix-web .
docker run --rm -p 8080:8080 --read-only --tmpfs /tmp \
  -e INQTRIX_BACKEND_URL=http://host.docker.internal:5100 \
  -e INQTRIX_PUBLIC_BASE_URL=http://localhost:8080 \
  inqtrix-web
```

For direct TLS in Compose, mount certificate material from outside the
repository through the supplied override; no second image or web service is
created:

```bash
INQTRIX_PUBLIC_BASE_URL=https://desk.example:8080 \
INQTRIX_WEB_TLS_CERTFILE=/absolute/path/tls.crt \
INQTRIX_WEB_TLS_KEYFILE=/absolute/path/tls.key \
podman compose -f deploy/compose/compose.stack.yaml \
  -f deploy/compose/compose.web-tls.yaml \
  --env-file deploy/.env.stack.secrets \
  --env-file deploy/.env.stack \
  up -d --build
```

The override applies that one required public origin to the web gateway, API,
and worker, so guest links, OIDC callbacks, source URLs, forwarded headers,
and WebSocket Origin checks cannot retain a different value from a paired
runtime file. It also disables the plain-HTTP account- and guest-cookie
escape hatches for the API; Direct TLS always restores `Secure` cookies and
the `__Host-` account-cookie contract.

The normal trusted-LAN stack remains HTTP-capable for signed-in users.
Account-less guest links remain disabled there; they require a real HTTPS/WSS
browser origin through direct TLS or a trusted edge terminator.

#### Direct host start

The same package runs directly on hosts where containers are not permitted. It is also the shortest way to verify a production `dist/` locally.

The browser observes the same contract in either packaging:

- Unknown paths outside `/assets/` serve `index.html` (SPA fallback);
  missing files under `/assets/` stay hard 404s.
- `index.html` (and every other non-asset path) is served with
  `Cache-Control: no-cache` so a redeploy is picked up immediately;
  hashed `/assets/` bundles cache immutably for a year.
- Proxied requests replace client-supplied forwarded Host/Proto metadata with
  the configured `INQTRIX_PUBLIC_BASE_URL`, the optional matching scheme
  override, or the gateway connection as the documented fallback.
  `X-Forwarded-For` gets the peer appended (in mode `gateway`, a peer in the
  web gateway's trusted list passes its chain unchanged, and any other peer
  replaces the chain with its own address), and `X-Real-IP` records the
  immediate peer, so per-client login rate limiting keeps distinct buckets. The raw
  request target is forwarded byte-identically (encoded path segments and
  repeated query keys survive).
- `/collaboration` preserves the public Host, Origin, cookies, raw query, binary
  frames, and upstream close behavior. It never starts or connects directly to
  the Node service.
- An unreachable backend answers `502 Bad Gateway`, with a
  60-second HTTP connect timeout; an unavailable collaboration gateway closes
  the socket visibly rather than degrading to polling or autosave.

The gateway requires a pre-built `dist/`. That build step and both supported
Python installation paths (uv and pip) are in
[Installation](../getting-started/installation.md#built-research-desk-with-the-python-gateway).

CLI arguments override environment variables; environment variables override
documented defaults. Startup validates `dist/index.html`, the backend origin,
and the TLS certificate/key pair before accepting traffic.

#### Gateway environment variables

| Variable | Default | Effect |
|---|---|---|
| `INQTRIX_WEB_ADAPTER` | `python` | Image/Compose integrity sentinel. The Python target accepts only `python`; another target accepts only `nginx`. Operators select the adapter through the documented image target or Compose override, not by changing this value in isolation. |
| `RESEARCH_DESK_HOST` | `127.0.0.1` | uvicorn bind host. Use `0.0.0.0` inside containers. |
| `RESEARCH_DESK_PORT` | `8080` | uvicorn bind port. |
| `RESEARCH_DESK_WORKERS` | `1` | Worker processes. Above 1 uses uvicorn's multiprocess supervisor sharing one listen socket; the upstream pool and body caps apply per worker. |
| `WEB_CONCURRENCY` | unset | Not a second worker setting. A conflicting value is ignored with a warning; use only `RESEARCH_DESK_WORKERS`. |
| `RESEARCH_DESK_SSL_CERTFILE` / `RESEARCH_DESK_SSL_KEYFILE` | unset | Optional TLS termination; both must be set together. `RESEARCH_DESK_SSL_KEYFILE_PASSWORD` decrypts an encrypted key file. |
| `INQTRIX_BACKEND_URL` | `http://localhost:5100` | Origin the gateway proxies `/v1/*`, `/api/*`, `/health`, and `/collaboration` to. |
| `INQTRIX_PUBLIC_BASE_URL` | unset | Explicit browser origin when a trusted reverse proxy terminates TLS before the gateway; pins the forwarded scheme AND host. |
| `INQTRIX_EXTERNAL_SCHEME` | unset | Optional scheme-only override: pins `X-Forwarded-Proto` while the forwarded host follows the request. If `INQTRIX_PUBLIC_BASE_URL` is also set, both schemes must match or startup fails. |
| `INQTRIX_GATEWAY_*_HEADER`, `INQTRIX_GATEWAY_RESOLVER_HEADERS`, `INQTRIX_GATEWAY_TRUSTED_PROXIES` | unset | Mode `gateway` only: the identity header names and this process's own peer list; see [Gateway mode: web gateway variables](../configuration/settings-and-env.md#gateway-mode-web-gateway-variables). |
| `INQTRIX_MAX_UPSTREAM_CONNECTIONS` | `4096` | Per-worker ceiling for pooled backend connections; each open browser tab holds one long-lived SSE stream, and so does each open run view. At the ceiling every request through that worker waits up to 10 seconds and then gets a `503` with a warning naming this variable, page loads included, so size it above the tabs you expect rather than close to them. Connections open on demand, so the ceiling costs nothing until the load arrives. A stream takes two file descriptors, a collaboration WebSocket two more and an idle browser connection one, so the process needs a limit (`ulimit -n`) well above twice this value; at start the gateway raises its soft limit to the hard limit and logs a `WARNING` naming the need of the streams when the hard limit is below it or the raise is refused. Podman starts containers with a hard limit of 524,288 and Docker usually with one far above the need, so only a deliberately low hard limit needs action.  Helm: set via `web.maxUpstreamConnections`; the web pod has no `envFrom`, so `config:` reaches it only for the keys the chart re-emits (the identity header names of gateway mode among them). |
| `INQTRIX_PROXY_MAX_BODY_BYTES` | derived | Explicit request-body cap in bytes. Unset derives `INQTRIX_MAX_FILE_BYTES` + 10 MiB; mirror the backend variable in split-container setups or the gateway warns and uses the packaged default. |
| `INQTRIX_DIST_DIR` | `<repo>/apps/research-desk/dist` | Override when serving a `dist/` from a release artifact path. |
| `INQTRIX_COLLABORATION_MAX_FRAME_BYTES` / `INQTRIX_COLLABORATION_MAX_QUEUED_FRAMES` | `2097152` / `32` | Collaboration relay frame-size and queue-depth limits; keep in sync with the collaboration service. |

**Stopping.** On `SIGTERM` the gateway stops accepting connections, closes WebSocket relays at once and gives open requests up to 8 seconds to finish. The browser's event streams (at least one per open tab) never end on their own and are cancelled after that, so a stop with the user interface open takes a little over 8 seconds and ends before the 10-second stop timeout of Docker and Podman; keep the stop timeout at 10 seconds or more. In Kubernetes the pod's grace period (30 seconds by default) is longer, but open requests are still cancelled after 8 seconds. The browser reconnects when the gateway is back.

If the resolved `dist/` directory or `index.html` does not exist, startup fails
loudly and names the resolved path; run `npm run ui:build` first or point
`INQTRIX_DIST_DIR` at an existing release artifact.

### Backend notes (apply to both paths)

- `INQTRIX_SERVER_CORS_ORIGINS` can stay unset. The browser sees a
  single origin, so cross-origin preflight never happens.
- `INQTRIX_SERVER_API_KEY` continues to work transparently because
  both proxies forward the `Authorization` header verbatim. It does not grant a
  collaboration lease; live editor sessions require cookie auth.

## Runtime connection settings

`VITE_INQTRIX_API_BASE_URL` is a public build variable: it may hold only the API
origin, never credentials; Vite embeds `VITE_*` into the browser bundle.

When `GET /health` reports `auth_required: true`, a full-screen unlock gate
takes a runtime Bearer token, validates it with `GET /v1/runs`, and then sends
it on protected `/v1/*` requests and the SSE stream. It lives in React memory
only, never in `localStorage`, `sessionStorage`, project files, exports, logs,
URLs, or `VITE_*`, so a reload asks again; Settings > Security holds it too.

Settings > Licensing shows the license tag, the version, the usage notices and
the repository, documentation, and license links; the unlock gate carries none
of them. The Settings workspace takes the project name, license and source URL
from the `legal` block of `/health` and falls back to bundled project metadata
when the block is absent.

`/health` also carries an `ai_disclosure` block beside `legal`. See
[AI transparency](ai-transparency.md) for its markers and for what
is deliberately left unmarked.

The unlock gate is a UX guard, not the security boundary; the backend Bearer
dependency stays authoritative. For TLS and the CORS origin allow-list see
[Security model](security-model.md); add a restrictive Content Security
Policy at the hosting/reverse-proxy layer to reduce XSS token-exfiltration risk.

The desk starts every run with `POST /v1/runs` and `mode: "agent_kernel"`: the
kernel is the only engine a run of the desk starts on. The request carries the
session the run belongs to (`session_id`), the interface language
(`ui_language`), the browser's time zone (`time_zone`) and, once
`GET /v1/stacks` succeeded, the chosen `stack`; until then the desk leaves
`stack` out and the server's default stack runs the request. The desk does not
call `POST /v1/chat/completions`.

Incognito is not part of the desk; it is an option of the API (see
[Webserver mode](webserver-mode.md)). `POST /v1/runs` accepts
`"incognito": true` only for a `mode: "knowledge"` ask without `session_id` and
refuses it otherwise with HTTP 400; the spans of such a run carry no content,
and the server deletes the run `RUN_INCOGNITO_RETENTION_SECONDS` after it
ended. `POST /v1/chat/completions` takes the same flag and keeps the turn's
content out of the traces.

Every server answers `GET /v1/stacks`, the one source of model data; a server
built from injected providers lists them as one stack, `default`. The app
reads the models of the chosen stack there for the picker, the connection
settings and the system panel, and shows the stack selection from two stacks
on. A 404 from `/v1/capabilities` (an older backend) is swallowed; every
capability-gated affordance then stays hidden.

Project export persists completed runs as Markdown files under `search-history/`.
The YAML frontmatter carries the canonical `events` array for the agent protocol
and the report `references` array for the Evidence tab; there is no parallel
`agent_steps` field. On project load, older files without `kind`, `severity`, or
`references` are normalized so they still render.

## Brand and appearance

New browser profiles start with **Inqtrix Petrol**. Settings → Appearance keeps
**Inqtrix Blue** (`standard`), Slate, Graphite, and Sage available. A saved preset
is kept, both in the browser and in the account preference row. The browser saves
the preset when one is picked or applied from an account or a project, so a
browser that never did either shows Petrol after an upgrade; this includes every
browser of a deployment without per-user sign-in. The account row stores the
preset together with every other preference, so an account that saved any
preference while Inqtrix Blue was the default keeps Blue. A saved account
preference wins on sign-in; the lock screen before sign-in follows the browser.
Light/dark mode, high contrast, and chat bubble colors remain independent.
The fixed Petrol mark uses the appropriate light/dark asset in every preset and
monochrome artwork in high contrast. The lock-screen background follows the
selected preset; high contrast removes its decorative fade.

Runtime marks live in `apps/research-desk/src/brand`, with browser icons in
`public`. Their source is `assets/inqtrix-png-logo-kit-v6`; see its README for
explicit export instructions. Normal Vite builds and both web-image targets
include these files. Docker and Helm need no asset-specific settings or mounts.

Petrol account preferences require migration `0093_petrol_theme`. Upgrade the
API/worker image and web image together through the existing migration workflow;
Helm's migration Job uses the API image and the existing maintenance requirement
for installed-schema upgrades still applies. Preserve operator-provided image
tags/digests. A downgrade maps only saved `petrol` values to `standard` and retains
all other preferences. The upgrade itself changes no saved preference.

For isolated visual checks, the frontend test page
`/browser-tests/fixtures/auth-brand.html` renders the real lock screen without a
backend. It accepts `theme=light|dark`, `themePreset=petrol|standard|slate|graphite|sage`,
`contrastMode=standard|high`, `locale=en|de`, `mode=local|sso|apikey`, and `error` or
`busy` flags. `view=setup` shows owner setup. It is a development fixture, not a production route.

## Last report profile and Stufe

The research composer starts with the report profile the user picked last
(Schnell, Kompakt or Tief), together with that profile's preset for the
confidence target, the first queries and the rounds; without a pick it starts
on Tief as before. The Agent Desk composer starts with the Stufe the user
picked last while the server marks it available in `agent.tiers`, and on
`agent.default_tier` otherwise. Only a pick in a composer menu changes the
saved value. A Stufe picked on a page stays for that page; the research
composer keeps the picked profile across view switches, while confidence,
queries and rounds return to the profile's preset.

With a per-user session on a server with durable persistence both picks are
account preferences (`last_research_profile` and `last_agent_tier` in
`account_preferences`) and follow the user to every device. Anonymous use,
API-key use and the demo keep them in the browser. The account row arrives
after the first paint, so a composer follows it as long as it is untouched:
the research composer until one of its settings changes or a draft comes
back after a sign-in, the Agent Desk until a Stufe is picked on the page.
The row decides for its account, an empty pick included, so a pick another
account left in the same browser does not carry over; a project file without
a pick keeps the current one. Other tabs of the same browser take over a pick (and the
other appearance preferences and the language), so no tab saves an older
value back with the whole row.

Research run cards name the profile a run was started with ("Profil:
Kompakt"), read from the request the run stored; a run started without a
profile, such as an API run, shows none.

The two columns require migration `0102_account_last_tiers`. Upgrade the
API/worker image and the web image together through the existing migration
workflow; an API or worker of the previous release does not work against the
new schema head. After the upgrade, reload every page that was open: a page
loaded before it saves the preference row without the two fields, so the
server stores no pick for them until that page is reloaded (the browser keeps
its own pick meanwhile). A downgrade drops both columns and the saved picks,
and both composers start on their defaults again.

## Related docs

- [Web server mode](webserver-mode.md)
- [Runs API](../extending/runs-api.md)
- [Deploy editor collaboration](editor-collaboration.md)
