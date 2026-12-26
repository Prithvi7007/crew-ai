# BAI (formerly CREW AI)

BAI is a private assistant powered by your existing local inference provider, with a FastAPI gateway, LangGraph, SQLite persistence, reviewed MCP integrations and a responsive conversation workspace.

Read [the BAI v1.0 guide](docs/bai-v1.0.md) for the current architecture, verified artifact handling, migration and release gates. Historical CREW AI API, configuration, package and service names are retained for compatibility.

## Historical foundation

**v0.18.3** adds semantic cross-conversation episodic recall, resilient hosted MCP execution and live private web search provisioning to the existing conversation continuity, semantic facts, two-profile isolation and persistent tasks. It retains the two isolated accounts and eight-character minimum password policy. The v0.18.0 design focuses on Chat, Memory, Tools, Tasks, and Settings. New browser chats select Engine V2 when the enabled runtime is available. The two-account installation runs the same code in two separately authenticated, privately stored runtime profiles while sharing the existing model backend. Production is not changed by a source release.

The [v0.18.0 release guide](docs/crew-ai-simple-0.18.0.md) documents the earlier workflow, deployment boundaries and acceptance checklist. The historical sections below explain preserved legacy APIs and previous capabilities, not the current default UI.

## Run locally

Use Python 3.12 and Node.js for the JavaScript syntax check.

```sh
make setup
export CREW_AI_USER=crew
export CREW_AI_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
# Store this password securely so you can enter it in the browser.
export CREW_ENGINE=v2
export OLLAMA_URL=http://127.0.0.1:11434
make run
```

Open http://127.0.0.1:8091 and use HTTP Basic login. Keep the app on loopback and use SSH or HTTPS for remote access. The password must contain at least 8 characters. Choose a long, unique random password for public HTTPS access. The sample environment file is a configuration reference; the app does not load it automatically.

## Verify

```sh
make check
make browser
```

`make check` exercises API authentication, streaming, history, partial failure, and build identity, then checks client JavaScript syntax and deterministic history-request races. `make browser` installs Chromium and exercises the real running client on desktop and mobile using a simulated Ollama server. These tests do not establish real model quality, hardware performance, or VPS deployment.

The GitHub workflow repeats these checks and packages the checked-out commit. The baseline passed hosted backend and Chromium flow checks. Follow the current pull request checks for verification of each proposed revision.

## Package a release

Commit the intended changes first, then run:

```sh
make package
```

The ZIP includes `release.json` with the version, full Git revision, and per-file digests. Its adjacent `.sha256` verifies the complete ZIP. Packaging reads committed Git content and refuses a dirty tree. Runtime databases, local environments, and generated output are excluded.

The app displays version and revision and exposes the same identity through authenticated `/api/status`. Local source runs show `development` unless `CREW_AI_REVISION` is set. A release ZIP identifies its packaged revision automatically.

Follow [deploy/README.md](deploy/README.md) before deploying. Production credentials, database backups, and deployment permissions stay outside GitHub Actions.

## Historical capabilities retained in the codebase

- Installed-model discovery and selection; initially select the smallest model with known size.
- Context selection, optional thinking, visible token streaming, and cancellation.
- Search saved titles and message text, rename a conversation, or delete it with named confirmation. Search remains active across chat and history updates.
- SQLite conversations and per-response first-visible-token time, wall time, token throughput, and load time.
- Connection retry preserves the current draft; saved history remains available while Ollama is offline.
- A connection/activity panel separates gateway reachability, upstream readiness, empty model lists and shared inference activity. Automatic checks recover the connection without replacing the draft, selection, search or operation feedback.
- Chat waits for the existing inference slot instead of failing when a coding job is running. Waiting/running chats and development jobs can be cancelled from the activity panel; Stop also closes the current browser request.
- Assistant responses render a limited Markdown subset using safe DOM elements, including headings, tables, lists, links and copyable fenced code. User messages remain literal; raw HTML and remote images are not embedded.
- Upload/select PDF, UTF-8 text, Markdown, CSV and code files. Answers show the original line/page excerpts sent to the model, retained with saved history. Uploaded code is data and is never automatically executed.
- Web search explicitly sends the message to a private SearXNG service and displays timestamped search excerpts/links. It does not fetch full pages. Unavailable search is shown honestly.
- Allow Python lets a compatible Ollama model invoke the offline runner. Exact code, stdout/stderr, status and downloadable artifacts remain inspectable in chat/history. Files are fresh per-run copies. No host execution fallback exists. Research controls report unavailable services rather than silently pretending to execute.

See [v0.5 scope](docs/v0.5-workspace.md) and [private services](deploy/research/README.md) for configuration, operational resource policy, verification and rollout. The chat gateway must never be in the Docker group; only the separately installed restricted Unix-socket runner controls containers. Local tests simulate providers. Real-container and browser CI are separate gates, and live SearXNG/Ollama tool verification remains a deployment check.

The gateway serializes inference. Chat context/output/history policy follows the submitted settings; supported requests span2K–125K, with model metadata validation above16K. Strict mode keeps all history or rejects overflow; recent mode retains fitting complete turns, and summary mode may summarize older turns. Byte estimates are not tokenizer counts or observed allocations. Thinking tokens are not displayed; throughput can include hidden reasoning. Cancellation close to completion can race with persistence: refresh history to verify saved state.

Use one worker and disable reverse-proxy buffering for `/api/chat`. Basic authentication supports private single-user testing; multi-user identity is future scope.

Chat waiting is tied to its browser stream and does not survive browser or service restart. Development jobs remain persistent; uncertain running jobs become interrupted after restart. The activity list is ordered by submission time for display, not a guarantee of cross-kind execution order. A model-loading wait is not reported as measured generation speed.

See [Windows task recovery](deploy/windows/README.md) for the reviewed installer, verification and restore instructions. A VPS health check cannot identify which desktop/SSH/Ollama component stopped. Desktop installation and live recovery verification are separate from this source change.

## Local-model development

The authenticated developer API uses persistent Qwen4 jobs with provider-aware default context, up to 262,144 on Betelgeuse or 125,000 on Ollama; older Local LLM Lab connector versions may still restrict their request schema to 125,000. It polls rather than holding a plugin call open during generation. [Development workflow](docs/qwen4-development.md) covers cancellation, model limits and measured allocation. [Conversation development evidence](docs/qwen4/conversation-management-evidence.md) records the real Qwen-authored feature, original proposals, repairs and independent checks. These developer jobs have separate output/context settings from browser chat.

## Projects, background runs and plugins (v0.6)

Choose **＋** beside Project to create a workspace. **Settings** saves instructions, the current model/context/output limit/Think option, history policy and selected files. Existing conversations and uploads remain in Personal. Named projects default to background runs; Personal can opt in beside the Web/Python toggles. Use **Runs** to reopen, cancel, retry or compare two runs. Refreshing closes a foreground stream; background work continues. A server restart interrupts an executing job without replaying tools, while queued jobs resume.

**Plugins** lists the built-in file, search and Python tools and their project grants. Install the included forecasting example or upload a JSON manifest, inspect its code/schema/digest, then explicitly enable that version. Custom tools also need **Allow Python** on the submitted turn and use the existing offline runner. Generic Python can be disabled while an approved custom tool remains enabled. Installation never grants network, host execution, package installation or credentials.

Try [examples/weekly-synthetic.csv](examples/weekly-synthetic.csv) with [examples/forecast-baseline.json](examples/forecast-baseline.json): select the CSV and ask the model to run Forecast baseline with column `attendance` and horizon `3`. This deliberately simple last-value baseline exports `forecast.csv` and `summary.json`; it does not claim model selection or validated accuracy. Inputs are copied to generated `/work/input/<file-id>.csv` paths. Validated custom arguments are in `/work/input/plugin-arguments.json`; outputs go in `/work/output`. Manifest v1 accepts flat string/number/integer/boolean parameters only.

Each background run freezes history, instructions, selected file hashes, request settings and enabled plugin code/versions. Changing grants or uninstalling affects future submissions; cancel existing queued/running runs to stop their frozen work. Reinstalling different bytes under an existing ID/version is rejected; use a new version. Retry is explicit, creates a linked run, and uses the previous request with current project instructions/grants. Compare exposes both recorded plans, code/results/artifacts and timings without inventing quality scores. Context is a requested allocation; byte estimates are not tokenizer counts or proof of Ollama's actual allocation. Requests above16K require verified model metadata.

The gateway still requires one worker. The same inference lock serves chat, analysis and development jobs. Project deletion is blocked while it has active work; files and conversations referenced by queued/running analyses cannot be deleted. Source changes do not activate a production rollout.

Operational memory boundaries: history selection preflights content and per-message overhead before materializing it (`CREW_HISTORY_BYTES`, default32MiB); recent mode snapshots only retained complete turns and records omissions. Custom code must fit the existing200,000-byte runner limit; flat parameter-schema metadata is bounded to32KiB and counted in the requested input budget. These are execution resource policies, not model context or quality claims.


## Durable agents and memory (v0.7 source)

New background runs use LangGraph with durable checkpoints. **Resume saved steps** continues an interrupted run with its recorded inputs/settings; **Retry** creates a new linked run with current project settings. Completed tool results have durable receipts. A dispatch without an acknowledged result blocks resume; it is never assumed safe to execute twice. A changed input, project memory snapshot, workflow/build version, or cancelled run requires a new explicit retry. Legacy runs keep their prior retry behavior.

**Memory** in the sidebar shows project facts/preferences across chats. Automatic capture is the default, selected by the user. Only exact quotes from the current user message can become automatic notes. Corrections made in Memory are authoritative and cannot be replaced automatically. Workspace settings also offer explicit-only or off. Turning saved project memory off does not delete chat history. **Summary + recent** is a separate conversation context policy; existing strict/recent preferences remain unchanged. Summaries are model-generated context with source message ranges, not primary evidence.

Deleting a source chat removes its automatic memories and summary; manual notes remain until forgotten or project deletion. Forgetting stops future recall; past messages and run evidence remain. API routes preserve project ownership and optimistic versions; memory data never enables tools or executes instructions. The new Memory details under answers show used/saved notes, summary provenance, warnings and maintenance time.

The same selected local model and inference lock serve answers and memory maintenance. Automatic extraction adds a model call; no faster-model substitution or hosted tracing is activated. Resource knobs: `CREW_MEMORY_CONTEXT_BYTES` (default4096), `CREW_MEMORY_SUMMARY_BYTES` (default2048), and existing context/history/tool budgets. Memory paging returns at most100 rows per request and has no total memory-count cap. Conversation recall uses the private local semantic embedding service. Facts, decisions and constraints require semantic relevance; standing preferences can provide scoped context. The Memory panel provides the saved-note inventory. If semantic retrieval is unavailable, no fact search fallback occurs and the original conversation history is retained. Summary usage/time is recorded separately from capture usage/time; shortened summaries are labeled.

Runtime state spans the existing application SQLite DB (facts, summaries, tool receipts and committed turns) and its sibling `.graph.sqlite3` checkpoint DB. Keep both in the private data directory. Future releases must back up both consistently while jobs are idle; no new host service or credentials are required. Dependencies are pinned and external LangSmith tracing is explicitly disabled around workflow execution.

[Scope and acceptance](docs/v0.7-agent-memory.md) describes verification. `scripts/evaluate_agent.py` compares two controlled gateways on identical synthetic conversation/cross-chat recall tasks using the same model/context. It creates and removes only its synthetic projects; supply credentials through environment variables. Real model/latency gains remain unmeasured until that evaluation runs against the candidate build and actual Ollama.

## v0.9 agent release candidate

See [release notes and verification gates](docs/v0.9-release.md). New `/api/chat` requests default to the shared graph; explicit `execution_engine: legacy` remains a compatibility opt-out for manual requests. New durable runs always use LangGraph. Older frozen non-graph runs retain their compatibility path. The historical serialized default is retained to preserve idempotency fingerprints. All model work shares one inference slot. No real-model performance improvement is claimed until benchmarked.

### Managed MCP connections (v0.13.0)

For a reviewed connector, configure `CREW_MCP_MANAGER_CATALOG_JSON` using the
pinned loopback server and flat read-only tool schema format in
[the MCP roadmap](docs/roadmap.md#v013-development-managed-mcp-connections-first-vertical-slice).
Then open **Plugins → Manage MCP connections**, supply the connector's
read-only bearer credential, connect, and explicitly enable the discovered
versioned tools for the project. Replacing a credential or disconnecting
revokes old tool grants. An operator must provision the approved connector;
this screen does not accept arbitrary endpoint URLs.

For a remote **2026-07-28 stateless JSON/HTTPS** MCP server, an operator can
instead provision the optional [controlled loopback relay](docs/mcp-remote-relay.md).
The relay pins the public IPv4 destination and verifies the reviewed HTTPS
hostname. CREW AI still connects only to a local endpoint and receives no
upstream credential. Older session-based transports, OAuth discovery and
arbitrary URL registration remain outside this increment.

### CREW Development Bridge (read-only adapter)

For the existing private Development Bridge on host loopback port 8777, use the
optional [Development Bridge compatibility adapter](docs/mcp-development-bridge.md).
It translates the legacy FastMCP initialization and JSON-only tool calls to the
managed MCP profile. Select a single reviewed repository and only the four
source-reviewed read operations (status, source file, diff and test-job status).
The existing Bridge's write, VPS, maintenance and release tools are never
offered by this adapter. No service is started or configured automatically.

### Direct MCP connectors (v0.15)

In **Plugins → MCP connections**, select **Use Development Bridge** (the existing
private Bridge on this VPS) or enter a public HTTPS Streamable HTTP MCP endpoint
and bearer credential. Choose **Add MCP server**. Discovery is read-only and
all tools initially remain disabled. No separate relay or provider is needed.

- Review an eligible read tool, then enable it in the current project's tool
  list. Remote read-only annotations are hints, not authorization.
- For a Development Bridge action, **Enable with approval**. The exact proposal explicitly names any required repository; the Bridge enforces its own allowlist. The existing proposal engine then lets Qwen4 prepare an action;
  the human must review and approve the exact arguments/digest before it runs.
  Provider acknowledgement is not independent evidence that a change occurred.
- Refresh on schema changes; a changed contract is unavailable until reviewed
  again. Revoke or disconnect to deny future calls, including pending proposals.
  An already-dispatched operation may finish.

This first direct connector supports Streamable HTTP (JSON or SSE responses,
including negotiated sessions) with flat primitive schemas for public HTTPS IPv4 endpoints with bearer
authentication; the private Bridge also supports its native array/nullable parameters. The built-in private
Bridge is the only direct loopback endpoint. OAuth, stdio, legacy SSE GET
transport and complex argument schemas are not supported in this version.
The private Bridge exposes its live advertised catalog, including its native
repository, diagnostics, REA, terminal, maintenance and release operations.
Use **Refresh tools**, then **Enable all Bridge tools** in the desired project
to review read-only operations and enable approval-gated proposals in one
step. Only reviewed read operations execute directly; unknown/new operations
are approval-only, and newly discovered or changed tools require review.
The Bridge retains repository authorization, host approval and release gates.
Approved Bridge responses are saved as bounded provider receipts; they do not
prove an external mutation succeeded. Existing operator-configured connectors
and scoped write relays remain unchanged.

### v0.16.0 reliability

Durable chat runs pause at a linked exact MCP write proposal. Approve or reject in the current chat (or the Plugins audit view). The worker resumes from the checkpoint with the actual project-bound provider receipt; acknowledgement does not establish independent target verification. Rejected, expired or unknown outcomes stop dependent operations. Pending operations survive refresh and same-revision restart. A run is not resumed automatically across application revisions. Never retry an uncertain external mutation.

Two private profiles pin the shared CPU MiniLM service; standalone development can set `CREW_MEMORY_EMBED_MODEL` and `CREW_MEMORY_EMBED_URL` to a reviewed private local embedding endpoint. Semantic recall caches normalized vectors per note/version/model, lazily backfills 48 notes per turn, and ranks the indexed project corpus by cosine similarity alone. Unindexed notes are not retrieved by a secondary method. If embedding is unavailable the UI explicitly reports semantic unavailability; dialogue history remains available and no keyword fallback, hosted service, or automatic model download occurs. Existing memory text, provenance, deletion and project scope remain intact. See [private CPU semantic memory](deploy/memory-embedding.md) for provisioning and acceptance.
