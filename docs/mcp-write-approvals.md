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
