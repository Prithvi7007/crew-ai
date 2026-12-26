# Reviewed provider export contracts

The Engine V2 provider-export adapter is disabled by default. An MCP result
containing a URL, path, or "completed" status does not create a BAI file.
Ordinary embedded MCP resources retain their existing behavior.

## Operator enrollment

Set `CREW_PROVIDER_EXPORT_CONTRACTS` to a private absolute JSON file owned by
the gateway's effective user, mode 0600. Never put the file or provider
credentials in the public repository. The file has a finite `contracts` list
and schema version 1. Each row explicitly identifies:

- `adapter`: `id-status-https-pptx-v1`, the supported exact id/status and
  same-origin PPTX export path shape.
- `scope`: `profile_id`, `project_id`, and the authenticated `actor_id`.
- `review_revision`: the operator's unique review revision.
- `endpoint`: exact configured HTTPS MCP endpoint.
- `path_prefix`: the exact authenticated provider principal's export directory (not a shared parent directory).
- `identity_rule`: a reviewed identity binding in the provider path, one of
  `presentation_id_segment`, `job_id_segment`, `presentation_id_filename`,
  or `job_id_filename`; alternatively `authenticated_status_path` for a
  provider that returns an opaque export locator. Do not enable unless the
  actual provider contract and tenant isolation are demonstrated.
- For `authenticated_status_path` only, `ownership_proof` is mandatory:
  `method` must be `owner_scoped_job_and_export`; `receipt_sha256` identifies
  the private operator-reviewed qualification receipt; `service_revision_sha256`
  identifies the qualified provider deployment; and
  `owner_namespace_sha256` is the SHA-256 of the exact configured prefix.
  The operator must review positive exact-job/export checks and negative
  job-status AND file-access checks with a distinct, independently working
  account on controlled fixtures. A digest identifies that evidence, not
  an automatically verified claim. Do not enroll from a URL alone. Re-review
  when the provider deployment or ownership semantics change, even if the
  advertised tool schema did not change.
- `submit`: list of one or more exact approval-required submit tool bindings.
- `status`: one exact status tool binding.

Every binding has `server_id`, `tool_name`, `schema_digest`,
`connector_revision`, `grant_revision`, and `risk` from the actual active
project review. The connector revision is the existing per-tool full wire
contract binding, including the connection epoch and credential, not just an
endpoint hash. Review of output semantics and
credential ownership is separate from granting MCP tools. Never synthesize
a binding from a display label, model text, or a provider's self-description.

The enrollment cannot confer access or change risk. The status tool may
auto-execute only if it already has a current explicitly reviewed read grant.
For an approval-required status, the backend may **propose** the exact same-job
status after verifying the current private policy, project scope, schema and
the same run's durable completed approved submission. Each poll requires a
new ordinary exact operation approval and atomic claim; no approval is reused
and no grant is promoted to read. Do not ask the model to poll while an owned
provider job is pending: the backend parks the inference lease, paces successive
status proposals, and stops on a terminal observation, failed/rejected status,
changed review or elapsed monitoring window. The original submit is never
replayed. A status-only observation does not authorize this approval-required
monitor. A changed or removed binding is rechecked before proposal and dispatch.
Any binding or permission change invalidates new acquisition. Remove the row
or unset the configuration to disable new acquisitions.

## Custody and failure behavior

An artifact requires the same accepted run's acknowledged and approved
submission, a later authorized status receipt with the same exact argument
and returned job identity, a consistent terminal completed status, and the
reviewed export path. For opaque locators the exact authenticated status
receipt is authoritative, not a filename convention or model-provided path;
distinct jobs claiming the same decoded locator or presentation identity
within a run are rejected. The gateway rechecks current scope and grants before
claim and before committing bytes. DNS pinning, TLS SNI, HTTPS, no redirects,
a bounded download and isolated PPTX validation are mandatory. Neither the
provider URL nor its bearer is a client download credential.

An immutable completed local admission receipt reserves acquisition before the GET,
so interrupted reads can be recovered as unavailable without retrying a mutation.
A separate immutable local read receipt links both original MCP receipt
hashes, the reviewed contract, the acquired bytes and SHA-256. The original
provider result is not rewritten. The normal authenticated artifact endpoint
serves only verified bytes and rechecks receipt identity on reopen. Failed or
unavailable reads produce no downloadable file. A repeated status result
does not change the acquisition identity. Status observations alone do not
prove independent provider effects or file content accuracy.

This adapter does not claim support for other provider response shapes.
Direct MCP resource blocks continue to be validated through the existing
artifact store; other provider-specific adapters need their own controlled
contract evidence and explicit operator review.

## Opaque session artifacts and typed Markdown

`CREW_PROVIDER_ASSET_CONTRACTS` points to a separate operator-owned absolute
JSON file with mode 0600 and shape `{"schema":1,"contracts":[...]}`. It is
unset by default. Each row has `adapter`, exact `scope` (`profile_id`,
`project_id`, `actor_id`), `review_revision`, `endpoint` (HTTPS `/mcp` with
no port, path variation, query or fragment), and an `ownership_proof`
containing `method`, `receipt_sha256` and `service_revision_sha256`.
Bindings are the exact six-field reviews described above. Enroll only after
controlled byte/receipt tests and ownership review. A provider credential that
represents a single shared owner is not proof of separate upstream tenants:
BAI enforces its own project/profile/actor download custody separately.

- `session-job-result-asset-ref-v1`: method `authenticated_asset_ref_and_digest`;
  bindings `session`, `submit` (array), `status`, `result`, `asset`, all
  approval-required. An accepted, freshly created session (provider creation
  timestamp and non-shared idempotency key; no imported checkpoint), followed
  by exact same-run approved submission, successful terminal status, result
  and immutable asset metadata, establishes custody. Metadata must agree on
  identity, filename, format, length, digest and verification. Only CSV and PNG
  are admitted. The asset reference constructs the fixed authenticated
  `/assets/ar-...` path; a provider URL never authorizes network access. DNS
  pinning, same-origin HTTPS, bounded read, non-reflection checks and validation
  apply. An interrupted acquisition is not repeated on recovery. Clock skew
  that prevents proof of freshness is a fail-closed unavailable result.
- `document-markdown-receipt-v1`: method `typed_document_read_receipt`; one
  `export` binding with an explicitly reviewed read. The exact same-run
  `document_key` and unfiltered read arguments must match the returned typed
  document key and immutable operation claim. The returned Markdown is
  materialized as `returned-markdown.md` directly from its original receipt;
  no additional provider request, generated substitute, URL, or duplicate
  byte store. This is the exact returned Markdown, not an assertion that the
  original document or all its pages were fully represented. Other typed
  text fields, filtered exports and unreviewed bindings are not admitted.

Never add private endpoint bindings, proof hashes, operational receipts or
credentials to the public repository. Re-review after provider revisions or
credential/review changes. These adapters do not grant new tool permissions or
silently convert approval-required calls into reads.
