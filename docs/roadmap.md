# CREW AI delivery map

## Deployed baseline

v0.6.1, revision `dddf50ac4687df36e13f4c89341a416ce5365856`, is deployed at https://ai.cadacrew.fun. PR11 merged; approved deployment passed source/hash/auth/local/public checks, private copied-DB rehearsal, synthetic project/file cleanup, SQLite integrity/schema/all-table counts, service/config fingerprints and independent Local LLM Lab build/model discovery. Main CI48932548001 passed129 backend,18 deterministic client,45 browser and6 real-container tests plus native Windows recovery checks. Windows task recovery installation on the desktop remains separately unverified.

## v0.7 source development

See [agent/memory acceptance](v0.7-agent-memory.md). Background runs gain a real checkpointed LangGraph prepare/model/tool/finalize workflow, bounded web refinement, repairable tool validation and explicit resume. Foreground chat shares the native Ollama adapter and memory assembly while preserving streaming/cancellation semantics. Project memory is automatic by default with user correction/forget controls; summary+recent is selectable without changing existing strict/recent settings.

Local behavior checks include real separate-process checkpoint recovery, completed/unknown tool dispatch and post-final-commit crash boundaries, memory correction/isolation/forget/cascade and context budget. CI must verify actual browser memory/resume flows, existing regression journeys, real sandbox and Windows behavior at the final PR head. No v0.7 production activation or general model-quality improvement is claimed by source tests.

The Qwen4 memory validator task completed at requested/observed65536 context. Review corrected one normalization bug before applying its small pure helper. Source/evidence remain under docs/qwen4/v07-memory-grounding*. Real multi-turn model gains need the controlled same-model/context evaluation in scripts/evaluate_agent.py.

## Remaining work

- Complete independent reviews, current-head CI, desktop/mobile screenshot inspection, and reproducible evaluation before merge readiness.
- Deploy only after merge and exact root-command approval, including both application/checkpoint storage in backup/rehearsal.
- Measure memory extraction latency/precision and adjust recall/summarization using evidence. Semantic embedding retrieval, provider routing, concurrent inference and multiple user identities remain later choices.

## Betelgeuse provider candidate

Opt-in server-side provider switch retains Ollama as an explicit rollback, not automatic failover. Existing qwen4:latest project identifiers map to the single verified Qwen4 GGUF filename; upstream filesystem paths are not returned to the browser. Runtime context comes from /props; 256K request ceilings are available only with Betelgeuse selected. Chat, graph, memory, and developer jobs use the same streaming adapter and inference lock. OpenAI SSE tool fragments must complete before dispatch. Saved data and permissions are unchanged. Actual template thinking/tool support, token-budget enforcement beyond inherited byte estimates, disconnect cancellation, reduced-cache performance and idle/restart behavior require live acceptance. No deployment or live compatibility is claimed.

## Python output and bounded recovery fix

The sandbox provisions /work/output for ordinary model-generated scripts, preserving the existing registered-plugin contract for calls with the reserved plugin-arguments.json input. Tool instructions require idempotent directory creation and explain per-call filesystem isolation. Generic LangGraph turns preserve acknowledged tool results and an explicitly incomplete response when the existing tool budget is exhausted; no extra dispatch or automatic replay. Regression checks include real-container direct chart writes and failed Python persistence. The actual screenshot's final exception is not visible; live reproduction and a new runner image rollout are required.


## Adaptive execution upgrade (stacked on Python recovery fix)

The shared LangGraph workflow derives a deterministic, permission-bound execution policy from the current request and enabled schemas. Standard tasks permit up to three calls per enabled category; complex tasks permit ten web (including the initial retrieval), eight Python, four GitHub and three custom-plugin calls. Model rounds are capped at ten or twenty-four, respectively, plus one tool-free synthesis attempt. These are maximums, not target usage. Nondefault legacy shared-call configuration remains a conservative cap. Legacy non-graph requests retain their prior limits. Plans, usage and repair counters are carried in checkpoint state; no additional tool permissions or automatic replay of unknown outcomes are introduced.

Successful ordinary Python outputs can be copied into the next disposable container using checksum-verified, namespaced input files, at most twelve files and eight MiB subject to the existing input limit. This is a run-scoped handoff, not a persistent or shared filesystem. Registered plugin inputs remain unchanged. Failed executions return the exception tail and reject identical failed invocations with unchanged inputs. Explicit chart requests without a document format require a structurally checked PNG. Structural validity does not establish factual accuracy or visual quality.

The execution controller preserves acknowledged evidence and attempts tool-free synthesis on exhaustion. It exposes the budget and usage in saved evidence; no additional model-training or inference-engine changes are required. Full model-driven planning, semantic chart validation, UI telemetry and production performance comparison are later work. Source CI and isolated live acceptance are required before deployment.


## Native Auto tool selection and conversation working memory

Auto mode no longer requires a matching topic regex to offer the native GitHub
read and offline Python functions. Qwen receives available project-authorized
functions and selects them with the current conversation. Existing explicit task
contracts remain evidence/verification fast paths (including generated artifact
checks); they do not block native selection for unrecognized or implicit requests.
Manual and Chat only modes, explicit web consent, custom-plugin consent, current
project grants, repository allowlists, runner and argument checks, tool receipts,
budgets and checkpoint replay guards are retained. Optional schema availability
alone does not start an extra model planning call or execute a tool.

A new frozen, bounded conversation working-memory snapshot is derived from recent
acknowledged receipts owned by that conversation: authorized GitHub repository
names/read metadata, previous file and web source metadata, and Python execution
status/artifact counts. It contains no credentials, raw repository contents,
artifact bytes, Python source or stdout. Recheck grants before supplying the
snapshot, treat it as historical data, require fresh reads for current repository
questions, and never let it enable a tool. The run checkpoint remains distinct
from conversation memory. The regression reproduces the successful repository
list followed by “What's in humanizer?” with the model selecting the fresh read,
then an unrelated greeting with no read. Source CI and live Qwen acceptance are
separate from production deployment.


## Required GitHub evidence recovery (v0.10.4)

Live Qwen4 staging reproduced two successive native no-tool completions for
an explicit, authorized GitHub request despite a valid OAuth grant. The
controller had withheld both unsupported drafts but returned incomplete
without attempting the connector. New frozen plans allow one bounded
JSON-schema argument-selection pass only when GitHub is already explicitly
required, both native selection and ordinary replan omitted the read, and
the existing call/model/context budgets permit it. The model selects the
read operation and target; no additional topic keyword match was introduced.
The gateway validates the result against the frozen grant and executes the
normal tool node with live permission checks, receipts and replay protection.
Failed/ambiguous reads are not automatically replayed. Optional candidates
and unrelated greetings retain native tool selection without this recovery.
Old frozen runs retain their original behavior. The recovery is recorded in
evidence and invalid structured choices fail closed. Live staging against
the actual connector remains required after CI.

## v0.11.0 — generic runtime foundation (first vertical slice)

New Auto turns expose the capabilities granted by project settings, rather than
requiring a subject-specific intent match. The shared catalog declares each
tool's name, grant, argument schema, execution adapter and any frozen scope.
Web search and installed offline Python plugins are now native optional tools,
including when the user does not explicitly request a named tool. No optional
tool runs merely because it is available. Manual and Chat-only remain.
Auto web queries may be transmitted to search engines; the composer and plugin
catalog disclose this change. The model receives guidance to avoid transferring
private files, credentials, repository contents or sensitive memory in search
queries; this is not a guaranteed data-loss-prevention filter.

The graph checks live grants before dispatch, including the pinned installed
plugin digest. Tool receipts explicitly record status and acknowledged source
labels. For source-backed Auto drafts, a shared provenance contract withholds
uncited answers, permits one bounded tool-free correction, and falls back to
observed excerpts if correction fails. The validator verifies citation
provenance, not factual entailment or completeness. Existing repository
synthesis and artifact verification remain on their proven paths. Older frozen
runs do not opt into the new source-gate contract.

Local regression tests exercise automatic web search, omission/capability
denial following a real receipt, and end-to-end native selection of an
installed custom plugin without new intent routing. The test model and
connector fixtures are simulated; merged-main CI and live Qwen4 staging must
verify real behavior before production activation.

Remaining architectural work: migrate explicit required-tool contracts and
GitHub-only structured recovery into generalized obligation/recovery policies;
move concrete adapter dispatch and receipt shaping out of the graph; add a
generic structured capability/evidence evaluator for non-citation results and
claim entailment; build versioned multi-tool live evaluations and latency
benchmarks. The foundation is not yet a universal network-plugin runtime.


## v0.11.1 — receipt provenance and exhausted-budget synthesis

New frozen Auto plans use a separately versioned source-provenance contract.
Every connector source label is attached to an acknowledged or failed receipt;
only acknowledged excerpts and selected-file excerpts can substantiate a cited
answer. Empty search excerpts do not acknowledge successful evidence. Mixed
web/GitHub turns cannot use a failed connector's textual error as a citation.
The exhausted-budget, tool-free synthesis path now uses the same provenance
validator and falls back to observed excerpts without an extra model call.

Old frozen plans retain their prior provenance contract. This is structural
citation validation, not claim entailment or complete evidence coverage. No
new grants, connector permissions, dispatch paths or replay behavior are added.
Regression tests reproduce mixed successful/failed connector evidence and a
fabricated citation emitted by budget-exhaustion synthesis. Live Qwen4 staging
and release activation remain separate gates.

## v0.12 groundwork — versioned dispatch permission contract (in development)

Move the model-selected tool dispatch authorization decision into a pure,
deterministic engine. A new frozen plan records permission contract v1. The
decision combines the actually offered function, declared adapter, frozen
project grant, current project grant, immutable custom plugin digest and
required frozen scope. An unsupported adapter, revoked grant or ambiguous
plugin record cannot authorize dispatch. GitHub's adapter still intersects
frozen repositories with the live connection scope; the Python runner and
search adapter retain their existing controls. Previously frozen plans retain
their existing dispatch contract. This is a first increment; explicit
pre-retrieval and subsequent adapter generalization remain separate work.
There is no new permission, network plugin, write operation or release bump.

### Adapter contract and MCP boundary (v0.12 groundwork)

The server-owned, immutable adapter policy table is the shared authority for
supported adapter keys, built-in grants, custom plugin eligibility, required
frozen scope and expected receipt type. Model-selected calls dispatch through an
immutable handler registry, not a graph-level default-to-Python branch. Handler
and policy registration must agree; unknown or malformed adapters and mismatched
receipts fail closed. Search, read-only GitHub and isolated Python preserve their
existing I/O and receipt formats, and durable ledger claim/complete remains in the
graph. A missing acknowledgement is never automatically replayed.

The shared live authorization boundary now covers explicit search prefetch as
well as model-selected dispatch. A second model-selected check immediately
before claiming an operation covers revocations during the asynchronous runner
readiness check. This is not a distributed atomic authorization guarantee.
Existing valid receipts remain replay-compatible. Tests exercise all three
adapters, unknown/MCP adapter denial, malformed receipts, runner ambiguity,
explicit prefetch denial and post-readiness revocation.

The registry deliberately contains no MCP adapter, remote endpoint or new grants.
The next increment is authenticated, explicitly allowlisted MCP discovery and a
read-only adapter with pinned tool schemas, scoped grants and receipt validation,
followed by live tests. No server registration may be inferred from model output.

### v0.12 development: operator-pinned read-only MCP

The initial MCP adapter supports stateless JSON responses over authenticated
literal loopback HTTP addresses. Operators configure servers and exact reviewed
flat argument schemas in `CREW_MCP_REGISTRY_JSON` (no server configuration is
installed by default). Example shape:

```json
{"servers":[{"id":"warehouse","endpoint":"http://127.0.0.1:18091/mcp","token_env":"CREW_MCP_WAREHOUSE_TOKEN","tools":[{"name":"stock","description":"Read stock by SKU","input_schema":{"type":"object","properties":{"sku":{"type":"string"}},"required":["sku"],"additionalProperties":false},"read_only":true}]}]}
```

Set the referenced token privately in the service environment; scope the
credential to the reviewed read-only operation. Discovery in the Plugins dialog
lists only tools matching the pinned schema and a read-only annotation.
Discovery does not grant access: enable each versioned tool per project.
Auto mode selects enabled tools from their schemas, without topic keywords.
A fresh discovery and live project grant check precede dispatch. A changed
schema/configuration or expired discovery fails closed. Successful text results
become MCP evidence labels (M1, etc.); ambiguous dispatches are not replayed.

The server's read-only annotation is not proof of absence of side effects;
operators must review the connector itself and restrict credentials. Do not
configure arbitrary servers. The process-local discovery cache assumes a single
application worker; rediscovery is required after restart or expiration. No
legacy MCP handshake, SSE, redirects, server callbacks, remote URLs, write
tools, or general-purpose execution is supported. No production change is
authorized by this development work.

### v0.12 development: progress-based Auto execution

Auto mode no longer stops merely because it has made three tool calls or ten
model rounds. Authorized categories have no fixed numerical call ceiling; the
workflow continues while making progress and while the configured model context
and execution resources permit it. Identical acknowledged or failed calls are
not re-dispatched within a run. Consecutive failures block the failing category;
successful calls reset its failure streak. Explicit operator overrides
(`CREW_PYTHON_CALLS` or `CREW_EXECUTION_POLICY=bounded`) and Manual mode retain
bounded legacy behavior. Existing persisted checkpoints keep their saved policy.
Specialized recovery, provider timeouts, graph recursion safety, filesystem
and connector limits remain in place.

Automatic generation reserves output dynamically from verified context rather
than imposing the former 16,384-token maximum: up to half of the context
(e.g. 32,768 at 65,536 and 62,500 at 125,000), reduced when required inputs need
more room. Continuations are governed by available context rather than the old
two-continuation ceiling. Persistent Local LLM Lab tasks default to half the
requested context when omitted; callers can request a larger explicit output
allocation below the context size. Use persistent tasks rather than the legacy
synchronous lab connector path, which may impose an external response limit.
No live provider or production acceptance is implied by local tests.

### v0.12 development: verified 256K Betelgeuse capacity

With Betelgeuse selected, chat Auto and omitted persistent developer-job context
default to the provider ceiling of 262,144 tokens, constrained by verified
runtime context and the optional operator override. Ollama retains its prior
125,000 ceiling. Large conversation histories reduce the automatic output
reservation so more recent history can fit; the short-input allocation at
262,144 is 131,072 output tokens. Estimates use UTF-8 bytes, not exact tokenizer
counts. An explicitly requested context that exceeds runtime capacity is
rejected; an omitted developer context adapts to the observed limit. Explicit
output budgets are not silently lowered. The existing external Local LLM Lab
connector schema may still limit its requests to 125,000 until refreshed
separately. A production activation must verify the effective environment
(in particular `CREW_AUTO_CONTEXT_MAX` and `CREW_PYTHON_CALLS`) and live
256K request/observed-context metrics. No production modification is made here.

## v0.12.0 first agentic execution release candidate

Release scope: permission-bound dynamic connector catalog, versioned adapter
registry, authenticated operator-pinned read-only MCP, progress-based Auto
execution, and provider-verified 256K Betelgeuse context. This is not yet the
full generalized execution engine: GitHub writes, arbitrary third-party MCP
registration, remote MCP transports and write approvals remain out of scope.

Acceptance gates before production: merged-main CI and source checksum;
isolated copied/fresh SQLite and independent checkpoint database; synthetic
read-only MCP discovery and actual model selection/receipt, revocation and
schema-change checks; Auto execution beyond former call ceilings; live
Betelgeuse completion at an allocated 262,144 context with observed usage
reported (progressively larger inputs, not merely requesting a large window);
existing GitHub, Python and web behavior; production service/DB integrity and
rollback readiness. Do not enable real MCP connectors or change the running
provider/environment without separate reviewed approval.

### v0.13 development: managed MCP connections (first vertical slice)

The Plugins dialog now offers **Manage MCP connections**. An operator supplies
`CREW_MCP_MANAGER_CATALOG_JSON` with the same strictly validated format as
`CREW_MCP_REGISTRY_JSON` above. Its IDs must not overlap the legacy registry;
the existing combined resource limits (four servers, sixteen tools) apply.
The token_env field remains a policy reference in the catalog, but the managed
connection credential is supplied in the UI, not in that environment variable.
Only routes from this operator-owned catalog can be connected. A local relay
that an operator already provisions can be declared like any other loopback
connector; direct user-supplied remote URLs and a remote relay implementation
are not included in this slice.

Connect tests authenticated tools/list and exact schema/read-only matches
before saving a credential. It does not call tools or enable any project grant.
Use the existing discovery and versioned per-project checkboxes to review and
enable. A credential replacement or disconnect makes old grants unusable,
including after reconnection; reconnecting requires a fresh explicit grant.
Changes to the operator endpoint or catalog invalidate the saved connection.
Already in-flight requests cannot be recalled after dispatch.

Credentials reside in the service-owned `mcp-connections` directory next to
the configured chat DB (0700 directory, 0600 atomic records, owner/type checks,
no symlink following); they are not written to SQLite, plans, schemas, tool
arguments or API responses. This is restricted filesystem storage rather than
encryption at rest. Keep the existing HTTPS gateway and tightly scoped
read-only credentials; protect any host backups of these records. Use a single
gateway worker, as in v0.12; discovery requires refresh after process restart
or expiration. If an operator removes a catalog entry, its record is unusable;
the operator can remove the obsolete credential file or restore the approved
entry and disconnect it. Never log request bodies containing credentials.

Verify with a synthetic authenticated loopback MCP, grant/receipt regression,
credential replacement/revocation, malformed requests, wrong origin, credential
storage failure, changed catalog and mobile browser connector workflow. No
real endpoint, credential, production release or service restart is part of
this PR. Subsequent increments: controlled remote relay, actual Development
Bridge compatibility and integration, then separately approved write workflows.

### v0.13 development: controlled remote MCP relay (second vertical slice)

A separately launched loopback-only process, `python -m mcp_remote_relay`,
relays one reviewed server via HTTPS on port 443 to an operator-pinned public
IPv4 address. The DNS hostname remains the TLS SNI/certificate verification
name and HTTP Host; no DNS resolution of the target, redirects, proxy
environment or arbitrary URLs are allowed. Explicit IP pinning requires
operator review when the upstream changes address. Relay and upstream bearer
credentials are separate; only the relay's bearer credential is entered in
CREW AI. Use a distinct nonprivileged service account and operator-controlled
egress firewall.

The relay validates the existing stateless JSON-only protocol, exact
read-only tool schemas and argument constraints. It lists only matching
operator-approved tools, repeats schema discovery before dispatch to reject
drift, and makes no automatic tool retries. The relay's nonsecret policy
digest is part of the CREW catalog and grant fingerprints; the relay rejects
requests carrying a different digest. A replaced policy requires a new
connection and explicit grant. Rotate the policy epoch whenever upstream
credential identity or permissions change, and restart only the relay with
the reviewed configuration. Read requests already dispatched cannot be recalled.
See [operator setup and limitations](mcp-remote-relay.md).

Verification includes actual local TLS hostname/SNI checking using a synthetic
certificate, numeric destination pin assertions, rejection of private/malformed
targets, credential separation, discovery and dispatch through a test relay,
upstream schema drift and policy replacement. Real remote endpoint and
Development Bridge integration, OAuth/session transports, generic UI URL
registration, encryption at rest, and write workflows remain unverified
or deferred. No production relay is started by this change.

### v0.13 development: private Development Bridge compatibility (third vertical slice)

The existing bridge source was reviewed at
`Prithvi7007/crew-dev-bridge@26cacb229313053c116643fc74adb7092791c481`.
Its FastMCP 1.x service publishes a stateless, JSON-response HTTP endpoint on
host loopback port 8777; its functions do not supply read-only annotations.
A live connector status request returned the isolated bridge checkout and a
false production-access indicator. This verifies the existing ChatGPT
connector, not the new adapter or the running image's exact source revision.

The separate opt-in `mcp_bridge_adapter` process uses only that fixed upstream,
negotiates the legacy MCP initialization/notification exchange, declines
sessionful/SSE/redirect responses, checks bridge identity and the reviewed
string-only argument signatures, and creates read-only descriptors only for
four explicit reviewed source functions. One operator-selected repository is
injected into all calls; callers cannot select another one. The existing
Bridge does not support the crew-ai repository. The adapters' policy digest
binds repository, selected tools, fixed upstream, reviewed revision and epoch;
catalog changes revoke old grants. The upstream listener is unauthenticated
and must remain private, as already configured; the new local ingress has
its own bearer and requires the reviewed policy header. Writes, release/VPS
tools, arbitrary legacy endpoints and general OAuth/session support are not
implemented by this increment.

Verification includes the legacy handshake, unknown tools/missing annotations,
schema drift, repository injection, protected paths, tool failures and
a full synthetic model-selected managed tool call with verified receipt and
disconnect revocation. Real wire discovery against the deployed bridge,
its image provenance, and actual Qwen4 staging acceptance require separate
approved preflight. See [operator setup](mcp-development-bridge.md).

### v0.13.1: native MCP reliability and live acceptance

The native MCP reliability candidate `73c11a477746ae50acabf975c58ec6a4ef8ca0d4`
(PR #62) passed merged-main CI and isolated VPS staging (213 source files
verified against the CI package, SHA-256
`e716b7134b4349bdc567821aac46a32afcdff83f2e22d9e924992d3a358f5236`).

On 2026-12-18, the isolated live acceptance job
`8a3c23cd5c70e0a234524685a7f3c495` passed with the actual private
Development Bridge and desktop Qwen4 via Betelgeuse. With a disposable
database and credential, the test explicitly granted only the scoped
repository status tool, cleared the discovery cache, and requested a native
MCP call. Qwen4 reported the exact live branch and HEAD from one verified
runtime receipt; the cache recovered and no other tool executed. Runtime
metadata reported the existing 262144-token context limit (the acceptance
request configured a 32768-token context, not a full-context stress test). The progress execution policy was preserved.

The test rejected invalid bearer/policy, unreviewed writes, repository and
endpoint overrides, protected paths, and undiscovered grants. Disconnect
removed the credential/catalog and denied stale dispatch. The scoped
checkout's branch, HEAD and worktree fingerprint remained unchanged; the
temporary loopback adapter was removed. Production remained on
`a7939640d2d0af7a8ad957530ab1247eb6c4a7b1` with no observed production
inference activity during the test.

This is evidence for the read-only native MCP path, not for write execution,
all remote MCP servers, or production connector provisioning. A permanent
reviewed relay/catalog and explicit user/project grants require a separate
approved production rollout; production write workflows remain disabled
until separately scoped, reviewed and live-tested. This release metadata
change alone does not deploy or enable tools.

### v0.14.0: first autonomous-development vertical slice

The dynamic registry offers project-bound, operator-configured write **proposal**
capabilities to the model; actual source mutation is never a model-callable
capability. The trusted approval service performs discovery, exact one-use
digest approval, atomic dispatch claim, and conservative receipt handling.
The Plugins approval panel shows exact arguments, expiry and actual state.
Unknown outcomes block different pending proposals on the same grant.
The Bridge scoped-write provider is separately merged (PR #44), but its
running image and the dedicated private write relay still require isolated
acceptance and explicit activation. Existing read connector and existing
development worktrees are preserved. Branch, test, push and PR operations
must be implemented as separately reviewed capabilities rather than exposing
the unrestricted Bridge interface.


### Direct private Development Bridge parity

The private loopback Bridge now discovers the live supported catalog rather than
a ten-operation filter. A single explicit project action enables reviewed
read-only operations and approval-only proposals. The exact proposal names
its target repository; the Bridge's own allowlist and policy are authoritative.
Existing repository-scoped reviews are not silently widened. An explicit
bulk review replaces scope only for the current project; other project reviews
must not be overwritten. Changed or new contracts need renewed review.

Native Bridge array/nullable arguments, bounded payload sizes and approved
provider responses (tickets/job IDs included) support sequential workflows.
Receipt continuation remains conversation-scoped and does not grant authority,
prove a mutation, replay operations, or bypass independent Bridge host/release
gates. Other MCP connectors retain their existing policy. CI and live staging
must confirm the full running catalog; no live rollout is part of this change.

### v0.16.1 — precision recall and safe receipt reconciliation

- Bound automatic recalled notes to eight, rank semantic similarity relative to the strongest match, supplement with at most two strong exact lexical hits, and suppress duplicate topic notes in the recalled context (manual corrections first, newest otherwise). Retain existing project isolation, persisted embeddings, original notes, and byte budgets.
- Downweight ubiquitous lexical words and use word boundaries. Retrieval still uses one embedding request, with no extra reasoning call. This is relevance ranking, not proof of resolution of every contradictory fact.
- Add a user-authenticated, exact-digest reconciliation action on completed unknown write receipts, requiring independent verification evidence. Reconciliation records the user's attestation only; it neither replays the operation nor resumes the old run, and subsequent operations require fresh proposals and approval. In-flight dispatch remains blocked.
- Use generic preflight guidance for provider-specific target identifiers and avoid irrelevant tool calls. No connector schema or grant changes. Read-only discovery verified the deployed Bridge accepts `crew-ai` but not `Prithvi7007/crew-ai`; the provider compatibility mismatch needs separate verification and release.
- Verification: targeted ranking, isolation, budget, reconciliation, and no-replay regression tests; hosted CI and production deployment remain separate gates.


### Engine V2 — isolated MCP foundation (development, not active)

Base: `e56e05d1e5ef3ea2c83f542f8d8d3937b4136cda`. Feature branch: `feature/engine-v2`.
See [Phase 1 plan](superpowers/plans/2026-12-20-engine-v2-phase-1.md). No
changes to the active V1 runtime, grants, SQLite schema, checkpoints, UI,
inference settings, release version, or production service.

- `engine_v2/mcp_session.py` uses the official MCP SDK and caller-owned
  sessions. The adapter uses SDK typed requests rather than convenience
  output validation to enforce an offline JSON Schema resolver; errors and
  structured data are preserved, and known configured secret values are
  redacted. There is no retry or automatic invocation of undiscovered tools.
- `engine_v2/catalog.py` retains complete schemas, deterministic readable
  identity aliases with a collision-resistant identity suffix, per-tool
  rejection diagnostics, independent schema digests, and conservative risk
  classification. Duplicates do not hide unrelated tools.
- `engine_v2/authorization.py` is a pure decision boundary: active reviewed
  grant, project/tool/schema/revision binding, finite JSON arguments and exact
  approval. A matching write approval returns **ready for atomic claim**, not
  permission to dispatch without a separate durable claim, and is not an
  active application endpoint.

Evidence: the untouched baseline Bridge pytest job returned 599 passed,
8 skipped and 57 browser tests deselected. The first candidate Bridge pytest
job returned 599 passed, 24 skipped and 57 deselected; the added tests were
skipped because MCP/JSON Schema test dependencies were absent. On the
independent development executor with MCP 1.29.0 and jsonschema 4.26.0,
20 new tests passed including actual FastMCP stdio and Streamable HTTP,
nullable/list/nested schemas, pagination and duplicate diagnostics, 1 MB output,
server errors, exact grant/approval decisions, known-secret redaction and
indirect external-reference rejection. HTTP instrumentation observed one
initialize, one tools/list and six tools/call for the contract sequence.
Independent standards and spec reviews identified the duplicate-discovery,
unsafe-output-schema and indirect-reference defects; all were covered by
failing-then-passing regressions. The local SDK emitted an upstream Pydantic
settings forward-reference warning; it did not fail the tests.

Reproduce in a **separate** Python 3.12 virtual environment:
```sh
python -m venv .venv-engine-v2-contract
.venv-engine-v2-contract/bin/python -m pip install -r requirements-engine-v2-contract.txt
.venv-engine-v2-contract/bin/python -m unittest discover -s tests -p 'test_engine_v2*.py' -v
```
The opt-in manifest is a candidate set of exercised direct versions, not a
verified clean-install lock. The offline executor had no MCP wheel cache;
a clean install could not be proven. Production dependency pins are unchanged.
The isolated Bridge's ordinary regression check alone does not cover V2.
A clean-install, non-skipped CI contract job and compatibility validation
against the runtime lock remain gates before activation/integration.

Remaining: actual endpoint and credential lifecycle/reconnect integration,
secure per-project grant migration, durable atomic dispatch, context-aware tool
selection, LangGraph orchestration and checkpoints, UI diagnostics, real-model
and production acceptance. V1 remains the only running engine.


### Engine V2 Phase 2 — project grant registry and context-budgeted exposure (isolated)

Base: merged Phase 1 PR #71, `30015f13e153851be6b8450b86755447fe13a69d`.
See [Phase 2 plan](superpowers/plans/2026-12-20-engine-v2-phase-2.md).

- `engine_v2/grant_store.py` defines an additive, caller-owned SQLite
  schema for project/server/tool review, independent of the MCP SDK.
  Reviews and revocations compare-and-swap exact revisions; connector
  revision, schema digest and active state are bound to the grant.
  Foreign key cascade follows the existing projects table.
  It is NOT called on V1 database initialization or production.
- `engine_v2/registry.py` intersects current validated catalog snapshots with
  one current project-grant query; stale risk/schema/connection changes
  require new review. An authenticated review adapter can bind explicit
  review inputs to the current catalog before saving a grant.
- `engine_v2/migration.py` is read-only. It maps the exact enabled V1
  descriptor key and current owner/connection/review epoch to a matching
  current tool; write and non-equivalent grants require fresh review.
  It does not copy credentials, write scope, or permissions and does not apply
  any migration. It operates on trusted caller-supplied V1 records and V2 snapshots.
- `engine_v2/exposure.py` offers all authorized schemas if they fit; otherwise
  ranks by provided semantic score or local lexical relevance, with a
  `tool_search` capability for additional reviewed tools when it fits.
  Budget is based on caller-supplied remaining context and policy fraction;
  no fixed tool count, schema truncation, or regex intent routing.
  Schema cost is exact serialized UTF-8 bytes, not model-token measurements.
  Semantic embedding scores are an integration seam, not a verified live index.

Evidence: local development executor ran **38 V2 tests passing**, including
18 new Phase 2 tests; existing SDK warning persists. The SQLite tests use
real SQLite with project FK and verify additive behavior, isolation, stale
connector/schema denial, CAS/revocation and no V1 settings changes.
The exposure test admits 150 tools when the budget fits without a hard
count ceiling; overflow preserves the exact byte budget and only searches
the supplied reviewed registry. Independent standards/spec reviews found
a stale direct review epoch association and malformed schema digest failure;
both reproduced and now pass regressions.

No active routes, database migration, endpoint changes, deployed code, V1
plugin policies, or inference configuration changed. Actual SDK clean-install
compatibility is still unverified. UI preview, verified connector lifecycle,
real semantic ranking measurements, atomic per-write claims and the
new LangGraph run lifecycle remain integration gates. The reviewed grant
store does not itself authenticate or dispatch; only trusted app code may
call review/revoke with fresh catalog snapshots.


## v0.18.3 — cohesive memory/tool/search release candidate

The deployed v0.18.2 tree lacked automatic previous-conversation recall of
questions, used the same short deadline for discovery and remote tool
execution, and had no configured web-search service. This release adds
project-scoped semantic episode retrieval alongside independent working
history, summaries and durable facts; bounded background index completion;
a separate per-call MCP deadline and honest partial read recovery; and a
private SearXNG provisioning procedure. Automatic recall never requires a
model-initiated memory call or uses lexical fallback. Project/user isolation,
explicit permission and no-unknown-mutation-replay remain mandatory.

Release gates: exact candidate source tests and hosted CI; actual Qwen4
ordinary conversation recall in a new chat and after restart; actual single-run
DeepWiki structure and question results and durable receipts; real web
queries with cited results in Auto and Manual; existing browser working
history, correction, summary, scheduled Microsoft Learn read and restart
persistence; both profiles isolated. Only after the live gate passes and
the checked revision is merged can the production release be activated.
This source entry is a target checklist, not evidence that those live gates
have already passed.
