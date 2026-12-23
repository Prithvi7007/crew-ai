# Native operation reliability (0.19.0)

## Reproduction

On 0.18.9, a user explicitly invoked a currently reviewed MCP publish tool
with a complete JSON argument object. The operation contract identified the
tool, Qwen4 finished with zero calls, and the workspace remained checked but
unpublished. A separate stale check-tool grant previously blocked validation;
the provider's error was returned but was not shown in the answer.

## Invocation

For a single operation with known arguments, use:

```text
Invoke the native TOOL_NAME tool with exactly these arguments: {"argument":"value"}
```

The exact form resolves only one currently reviewed tool (or its exact alias
shown in Tools), validates the JSON against the reviewed schema and enters the
same checkpointed dispatch, approval, claim, receipt and job monitor as a
model-selected call. It does not grant permissions, bypass approval, invent
arguments, or execute a second operation. Malformed or ambiguous invocations
fail closed. A stale tool review must be renewed by the operator.

Natural-language single named requests that reach assessment with no native
attempt can use a structured argument planner; that planner sees only the
current request and one reviewed schema. Its values must be explicitly
present in the request and match the schema. Ambiguity is returned as a
clarification, not a guessed action. Multi-tool conversation and planning
continue through the existing native model loop.

Provider errors appear as bounded, redacted diagnostics in exact reports,
general failure summaries, and approval cards. Completion of an approval
record does not mean the provider succeeded. A repeated identical mutation
after rejection or known error is not reapproved blindly within the same run;
a provider prerequisite must change before a failed call is reconsidered.
Unknown outcomes still use the existing no-replay ledger. Provider-specific
workflow gates are not replaced by the generic orchestration layer.

The development prompt explicitly requires preservation of failing acceptance
assertions and a documented reason for changed requirements/tests. This is an
agent policy, not a semantic proof that an arbitrary test has not been weakened.
Independent acceptance test fixtures remain necessary.

## Gates

- Exact user request, missing/stale review, ambiguous names and invalid JSON/schema.
- Checkpointed approval, rejection, provider error, success and asynchronous
  monitor at the actual graph/ledger seam.
- Actual isolated Qwen4 + Developer BOX: checked digest, publish PR, CI proof,
  merge, healthy release, rollback, rejected mutation, provider error, stale
  grant diagnostics. No production deployment until the live gate passes.


## v0.20.0 — scoped autonomous execution and job freshness

The native execution path now monitors active jobs submitted by reviewed read
operations as well as writes. Reviewed job-status calls refresh active
snapshots; terminal, ordinary and failed reads continue to be deduplicated.
Checkpoint replay still returns its original receipt, never a new invocation.
Waiting is performed by the backend graph before another model turn, with
the existing elapsed monitoring window and inference-slot release.

Explicitly directed workflows are scoped to the reviewed connector and
permitted action risk. Recovery selects one tool using current reviewed
schemas, the current request, and actual scoped current receipts; it cannot
approve a mutation or guess an identifier. A natural named job-status request
with an explicit job ID can bind a unique reviewed read without a model
interpretation. Read and write prerequisites remain provider-owned.

Provider output is decoded for display and fenced literally, with the raw
receipt retained. Older indented receipts render as literal code too.
Active jobs without a terminal receipt are not marked complete. The isolated
browser gate exercises natural multi-tool CI verification and named status
in both actual Qwen4 modes after publication, alongside the original
approval, rejection, check, publish, merge, release and rollback gates.

## v0.21.0 — adaptive execution plan

The normal model turn serves as an intent router. Plain chat and explicit
exact native operations retain their fast paths. A proposed reviewed MCP
call now enters a dedicated checkpointed planner before dispatch, even when
the connector's display/host name does not match the user's wording. An
independent structured intent pass identifies separate current objectives;
a second pass maps every identified goal to dynamically discovered reviewed
schemas, explicit dependencies, or unresolved requirements. The planner
cannot omit an extracted goal. Additional prerequisites can be discovered
while executing.

The graph schedules eligible goals and persists their exact operation IDs,
tool/argument fingerprints and dependencies. Dispatch still performs live
schema, grant and approval checks and uses the existing durable ledger.
Provider job acknowledgement is not completion: successful terminal snapshots
must match the provider and job identity. Missing, unacknowledged, rejected
or failed steps cannot become successful through generated prose. Explicit
named operations cannot be replaced by a different tool. A replan may add
prerequisites or resolve arguments, not silently erase an unmet goal. Any
extension derived from additional missing requirements preserves prior goals.
Structured planning honors the chosen model thinking setting; simple chat
does not pay this inference cost.

Completion proves current receipts for the model-extracted goal plan; it is
not a proof of arbitrary semantic claims or a guarantee that every possible
natural-language objective was understood. The independent live acceptance
assertions still check the actual requested operations externally. Context
capacity, provider monitoring windows and count-free progress policy remain
in force; no connector-specific workflow or fixed iteration count is added.

The backend assigns stable goal identifiers after normalizing duplicate intent
wording. The structured plan must map every identifier exactly once. A compound
request's unambiguous explicit JSON arguments are bound to the reviewed schema
and not replaced with model guesses. Validation failures retain bounded
diagnostic evidence; only a distinct repair diagnostic justifies reconsidering
the same unexecuted proposal.

Equivalent read goals can share a single actual current receipt when their
provider, tool, argument fingerprint, reviewed schema, connection and grant
revision match. Both explicitly planned reads and automatic job-monitor reads
carry this same binding from the authorized durable dispatch; a monitor
operation need not be a separate planner node. A goal for a terminal job
result can reference the monitor's original operation and terminal receipt
without another dispatch. A cache hit is linked to its exact original durable
operation, not an unrelated result with equal text, and is not new evidence.
This never shares mutation evidence, an active or failed job, the wrong job,
an unacknowledged read, or a revoked binding. A subsequent acknowledged
mutation or later verified dependency requires a fresh read rather than
reusing an older result. Independently audited objectives remain required
regardless of whether the model plans the polling step separately.

### Unified route (v0.22.0)

Recognized natural MCP requests enter the adaptive node directly, before a
speculative native model turn. Model-discovered MCP proposals enter the same
node, and evidence-coverage continuations use that node rather than a separate
legacy argument or repair resolver. The model may still discover tools for
ordinary conversation; only reviewed operations are dispatchable.

Schema-labeled literal strings (including identifiers) can bind a fully
specified named goal inside the adaptive plan. Ambiguous or partial arguments
remain model-resolved; structured intent preserves independent goals and the
selected thinking mode. Explicit valid JSON remains the deterministic direct
invocation path. No legacy natural status shortcut or separate MCP selector
can bypass the plan. All modes share the same dispatch, approval, receipt and
terminal verification policies.


### Single intent and execution authority (v0.22.0)

The natural-language operation contract has been removed. Earlier version
sections describe historical implementations, not an additional current
classifier. A catalog name or connector reference is a discovery hint only.
The planner independently audits current-user objectives and answer
requirements (including an empty operation list for discussion-only
requests). Audited connector scope, read-only intent and monitoring choices
constrain the proposed plan; they are not permissions. An expressly named
approval-required tool can implement a read-only effect only for its own
audited objective; the reviewed exact approval is still necessary.

Each executable objective binds its own quoted source span, exact tool
identity when named, and schema-labeled or JSON arguments. This handles
repeated tools with different arguments. Natural MCP dispatch must be bound
to the current accepted adaptive plan, a validated explicit JSON invocation,
or an acknowledged job's reviewed monitor. Independent receipt verification
uses operation ID, call fingerprint and terminal provider identity, not a
second regex-derived action obligation. Source synthesis never decides to
perform mutations; continuation for missing evidence is read-only.

For example, searching for a stable software release cannot create a
deployment obligation just because the request contains "release". An
explicit request to release an application is still an audited executable
goal requiring the appropriate reviewed tool and approval. An old checkpoint's
operation_contract field is preserved for deserialization only and has no
runtime authority.

### Durable frontend recovery

Foreground request polling preserves the server-issued run identity and
request key until a recognized terminal state is verified. Transient
transport failures and canonical transcript errors retry with capped
backoff, without a permanent retry-count cutoff. An acknowledged request is
never automatically resubmitted; cancellation acknowledgement failure does
not prevent read-only status reconciliation. Unknown run states are not
terminal. Sidebar history refresh does not hold the foreground polling lock.

A completed response must still match the saved conversation and committed
user/assistant turn before the composer is released. Markdown or tool
evidence presentation failures are isolated from that identity check:
the client retains literal answer text, reports degraded presentation without
inventing an execution receipt. The server's durable execution,
approval and receipt semantics are unchanged.

### Independent objective coverage

The unified planner proposes a full-request objective graph directly from the
current request and the reviewed catalog. One independent review of the entire
request corrects the draft before dispatch, including missing earlier reads.
Each objective has a verbatim source anchor, reviewed alias, structured
arguments, and explicit dependencies. The validator rejects fabricated anchors,
dropped draft spans, unknown aliases, mismatched literals, invalid schemas and
dependency cycles. A dependency may supply an argument only through a current
verified receipt, not a guessed job or workspace ID. A missing argument remains
unresolved until it can be safely bound.

The runtime schedules the validated graph and reconciles immutable operation
identities with current provider and job receipts. A denied approval is a
terminal denied operation, regardless of whether reporting completes; pending,
failed and unknown operations cannot be reported as successful. Source-grounded
answer deliverables remain separate from operation outcomes. This replaces
separate model-driven intent extraction, coverage mapping and tool mapping;
there are no connector-specific workflow templates or new permission bypasses.
The review is model-based, not a proof of human intent, and live Qwen4 gates
must demonstrate autonomous mixed workflows in both thinking modes.

The chat shell also displays receipt-derived operation progress independently
of answer text, retains full provider evidence, and uses a restrained
Liquid Glass-inspired web material on navigation and composer controls only.
The project settings dialog includes a browser-local opaque mode; the existing
dark theme and native dialog, disclosure and approval semantics are preserved.

### Actual-model acceptance contract (0.22.0)

The adaptive planner uses constrained JSON completions with a reviewed tool
catalog and input schemas in the request, not necessarily the provider's
native function-calling field. Native function calls remain an independent
transport path, covered by the existing Betelgeuse tool protocol tests.
The isolated live observer now records only boolean metadata after a real
terminal provider event. Mixed and autonomous browser runs must each prove a
completed catalog-bound full-request proposal and independent review in their own thinking mode and complete
the existing exact receipt, approval, CI and lifecycle assertions. Hosted
provider/mode profiles must independently demonstrate real completed model
requests as well as the existing provider result checks. A constructed payload,
an unrelated earlier request, a mismatched model, or an interrupted stream
cannot satisfy this evidence contract. The trace contains no prompts, tool
arguments, credentials, model content, or private reasoning.

The native fixture run requires an explicitly pinned private repository base,
source-version marker and distinct candidate-version marker. This allows
repeatable acceptance after a previous test has merged and rolled back without
resetting GitHub history or changing production.
