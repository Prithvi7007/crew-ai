# Explicit MCP write approvals (development)

This first write-engine increment adds an authenticated API for exact, reviewed
mutations. It does **not** make writes available to the model, change existing
read-only tool discovery, provision a provider, or grant production access.
The write catalog is absent by default and the API denies every mutation until
an operator explicitly installs a reviewed write relay and project grant.

## Operator contract

Set `CREW_MCP_WRITE_CATALOG_JSON` only after reviewing the provider's source,
authentication, scope enforcement, and mutation/verification contract. Its
shape is `{"grants": []}`. Each entry contains exactly:

- `key`: unique write grant identifier.
- `project_id`: exact existing CREW AI project ID.
- `endpoint`: authenticated loopback HTTP MCP endpoint (distinct from read
  relays). Never point at an arbitrary external server or a general-purpose
  command executor.
- `token_env`: a separate high-entropy bearer credential in a
  `CREW_MCP_WRITE_*_TOKEN` environment variable. Never reuse read credentials.
- `relay_policy`: the reviewed relay's SHA-256 policy revision. The relay must
  independently enforce this header, the authentication credential, and its
  pinned tool contract; this is not a substitute for authorization at the relay.
- `tool_name`, `description`, `input_schema`: the exact reviewed operation
  and flat, closed JSON schema. The relay must explicitly advertise
  `annotations.readOnlyHint: false` and the exact input schema at discovery.
- `fixed_arguments`: nonempty, exact required arguments binding the grant to
  its intended target. For a repository file edit these should bind the
  repository, isolated feature branch, and reviewed file path. The relay must
  enforce non-default branch, safe paths, expected content revision, and
  permission checks itself; do not expose merge, release, production deploy,
  root/terminal, credential, or arbitrary network tools through this catalog.

This is a provider contract, not a production-ready Bridge write adapter.
Changing the catalog or credential invalidates existing proposals. The
operator must provision a dedicated write relay before real calls can work.
No API lets a model or browser configure write endpoints or credentials.

## Approval flow

All routes require the existing workspace authentication and an explicit
`project_id` query parameter. Mutating endpoints additionally require a
same-origin request.

1. GET `/api/mcp/write/grants?project_id=personal` to inspect eligible reviewed
   tools and their parameters. This does not call a tool.
2. POST `/api/mcp/write/proposals?project_id=personal` with exactly
   `{"grant_key":"reviewed-file-edit","arguments":{...}}`. This validates
   scope and schema and performs authenticated discovery. It does not execute
   a mutation. The response contains the canonical exact operation, proposal
   ID, SHA-256 digest, and expiration time.
3. Independently review **every** argument (including file content and
   expected source revision). POST
   `/api/mcp/write/proposals/{id}/approve?project_id=personal` with only
   `{"digest":"<exact proposal digest>"}` to explicitly authorize that one
   operation. An atomic SQLite claim occurs before dispatch, so the same
   proposal cannot be executed twice, even across concurrent worker requests.
   Approval expires after ten minutes. Project, grant, credential rotation,
   remote schema drift, and payload changes invalidate approval.
4. GET `/api/mcp/write/proposals/{id}?project_id=personal` for the durable
   receipt. `acknowledged` means the reviewed relay supplied an explicit
   successful protocol acknowledgement, **not** that independent postcondition
   verification has passed. `unknown` or `dispatching_or_unknown` means the
   external state must be checked before further work. Never automatically
   retry; identical pending or unresolved operations are blocked. No
   reconciliation/reset API is provided in this increment.

Proposals store full reviewed arguments in the private application database
to support exact approval and audit. Do not put credentials or unnecessary
sensitive data in operation arguments. Receipts store only a digest of the
provider response, not its content. The single-user workspace authentication
is the current approval authority; this is not a multi-user approval system.

## Remaining work before a live write-capable release

- A source-reviewed Bridge/GitHub write relay with provider-side isolation,
  expected-revision checks, and independently verifiable receipts.
- A user-facing review/approve UI and model-generated proposals; no automatic
  write dispatch from chat.
- Live isolated acceptance, reconciliation for uncertain outcomes, and
  production roll-out approval. Keep existing read tools and credentials
  unchanged.

## Scoped Development Bridge provider (next increment)

The dedicated `mcp_bridge_write_adapter` process provides the first reviewed
write implementation. Do not register it as a read connector or expose it
externally. The companion `crew-dev-bridge` change must be merged and its exact
source revision independently verified before staging.

Configure a dedicated relay instance with the following operator-owned fields
in `CREW_MCP_BRIDGE_WRITE_CONFIG_JSON`:

- `grant_key`, `project_id`: one explicit CREW AI write grant and workspace.
- `port`: unused loopback port, different from all read relays and 8777.
- `token_env`: separate high-entropy `CREW_MCP_WRITE_*_TOKEN` variable.
- `repository`: fixed Bridge repository selector.
- `branch`: exact disposable `feature/*` branch, not main.
- `path`: exact regular UTF-8 source file (or new file in an existing folder).
- `reviewed_bridge_revision`: actual source-reviewed Bridge deployment commit.
- `policy_epoch`: fresh 32-character lowercase hexadecimal policy epoch.

Set the matching exact repository/branch/path scope in the private Bridge's
`CREW_SCOPED_WRITE_TARGETS_JSON` operator allowlist. Leave both sides
unconfigured until an isolated staging plan has been explicitly approved.
The relay verifies the upstream protocol and schema from its fixed private
loopback target, while the Bridge independently enforces the exact scope,
branch, HEAD and old file hash under its workspace lock. The operator must
ensure the upstream deployed revision matches the reviewed revision; the
legacy MCP handshake does not attest the Git commit.

Generate the nonsecret write catalog with
`python -m mcp_bridge_write_adapter --catalog`. Use that exact output as
`CREW_MCP_WRITE_CATALOG_JSON` in the CREW AI service environment. The
`python -m mcp_bridge_write_adapter` process binds only to loopback and
requires the dedicated bearer and exact policy digest. No public URL,
arbitrary network target, credential forwarding or alternate tool selection
is supported. The generated catalog is distinct from the read catalog.

The only exposed mutation is `crew_write_file_scoped` with the exact
`repository`, `branch`, `head`, `path`, `content` and
`expected_sha256` arguments. Repository, branch and path are fixed by the
operator. Before dispatch, the relay independently invokes the scoped
verification operation to check the old hash. The provider repeats these
checks under its shared lock before publication. After one mutation call,
the relay makes a second, separate verification read and requires the
observed hash, repository, path, branch and HEAD to match. It returns a
sanitized receipt only on a match. Any ambiguous/failing response is treated
conservatively as unknown, and the exact operation must not be retried
without reconciling the actual target. The app stores the receipt digest and
retains its conservative `acknowledged` status; a user-facing verified
receipt display and reconciliation UI are still future work.

No commits, pushes, branch creation, PR creation, release, production or
general shell access is implemented by this relay. The existing 32 KiB
serialized write-argument transport boundary applies; this is not a model
token budget. Large source changes require a separate reviewed patch/upload
design. Never split a single edit into unreviewed mutations.


## v0.14.0 — model-prepared, human-executed proposals

When Auto mode is active and an operator-installed write grant belongs to the
current project, the native tool registry offers a uniquely named **proposal
preparation** function derived from its pinned schema and fixed arguments.
It is not the provider's write function. It rechecks the exact project,
credential/catalog revision and schema at dispatch, performs read-only
discovery, and records a pending proposal. It cannot invoke `tools/call`,
provide approval, or modify a file. Manual/Chat-only mode, explicit refusal of
MCP or writes, missing grants, or revoked/rotated policies deny proposal use.
No read tool grants or connector credentials are changed.

Plugins → Write approvals displays the current project's durable proposals,
including all exact arguments, digest and expiration. The user must expand the
review then confirm the one-shot approval action. The browser sends only the
proposal ID, project and digest on approval. A server-owned receipt distinguishes
a pending proposal from a provider acknowledgement. Unresolved outcomes block
other approvals/proposals for that same grant; inspect the target before
continuing. No automatic mutation retry or implicit approval is available.

This increment intentionally does not grant branch creation, test initiation,
commit/push, pull request creation or production access. Production remains
write-disabled until the merged Bridge image and dedicated relay are staged
against a disposable feature checkout, real Qwen4 is accepted, and an exact
activation plan receives separate approval.

### Proposal-only native execution reliability

Read-tool availability and proposal-tool availability are separate. A project
with an operator-approved proposal grant but no MCP read grants still receives
the native proposal function and truthful proposal guidance. An explicit
positive request to prepare a write proposal requires a durable pending result,
not merely an assistant assertion: the graph withholds an unsupported draft,
permits one correction through the same frozen tool permission boundary, and
reports an unprepared outcome if no pending record is obtained. Optional tools
remain model-selected; questions about the flow, explicit refusals, Manual
mode, and Chat-only mode never force proposal creation.

This does not relax the exact schema or grant scope. The model must supply the
required source arguments (or the explicit user-literal reference below); invalid or missing values cannot be silently
rewritten or invented. A successful pending preparation is not a read receipt,
write acknowledgement, or approval.

### Exact literal arguments (lossless model selection)

For byte-sensitive text edits, the current user can name one authorized
`propose_write_…` function and explicitly supply **exact JSON arguments** as
the terminal JSON object of the request. For example:

    Use the MCP write proposal preparation tool <authorized alias> with the exact JSON arguments:
    {"repository":"example/demo","branch":"feature/test","path":"docs/test.md","head":"<exact head>","expected_sha256":"<exact current file hash>","content":"line 1\nline 2\n"}

Use the actual reviewed schema, alias and precondition values for the selected
grant. JSON escapes are decoded once: `\n` represents LF, `\r\n` represents
CRLF, and `\\n` represents the literal two-character sequence. No trimming,
newline conversion, Unicode normalization or model transcription is applied.
Invalid, duplicate-key, incomplete, out-of-scope or ambiguous terminal objects
are rejected before a proposal is recorded.

For this explicit request only, the model receives a reference-only proposal
schema: `{"arguments_ref":"current_user_exact_arguments"}`. It must invoke that
function; the application binds the verified user-authored argument object
from the frozen current-turn plan, not model-generated replacement values.
The reviewed relay schema, scoped grant, discovery and revision rechecks,
pending digest, human approval and one-shot dispatch remain unchanged.
Ordinary natural-language edit proposals still use the reviewed argument schema
and need human review of the exact generated content.
