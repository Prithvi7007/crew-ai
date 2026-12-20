# CREW AI Engine V2 — Phase 1: MCP boundary and contract verification

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Prove a standards-conformant MCP boundary with full schemas, readable stable tool identities, reviewed risk policy, reusable sessions, and faithful results, without changing the production execution path.

**Architecture:** Introduce a separate `engine_v2` package alongside the current v0.16.1 engine. Keep existing endpoint/credential ownership and approval invariants; the new transport is initially exercised only by contract tests. Later phases wire it to per-project grants, the new LangGraph loop, and the existing application shell behind an explicit engine selector.

**Tech Stack:** Existing FastAPI, SQLite and LangGraph; official MCP Python SDK, jsonschema; unittest/pytest contract tests using actual FastMCP server transports. SDK 1.29.0 and jsonschema 4.26.0 are available in the local development environment; verify compatibility with the repository's pinned dependency set before changing runtime requirements.

**Spec:** CREW AI Independent Audit and Proposed Architecture, 2026-12-20, main e56e05d1e5ef3ea2c83f542f8d8d3937b4136cda, sections 3–9. This is the first independently testable phase, not a claim that all nine root causes are solved.

## Global constraints

- Branch `feature/engine-v2` from e56e05d; no main changes, merges, deployments, or production database access.
- Keep V1 running, existing auth, SQLite chat/project/memory data, Python sandbox, existing approval ledger and checkpoint inspection.
- No hardcoded tool, plugin, or repository routing. No arbitrary per-category tool limit.
- A server's annotation is a risk classification input, never authority to grant permission. No ungranted, changed-schema, unknown, or write call dispatches as read. An explicit authorized grant and reviewed classification are required before running anything.
- Unannotated tools default to approval-required; explicit destructive annotation is treated conservatively. Operator-reviewed overrides must be auditable. Never rely on tool names for safety.
- Do not follow URLs or external schema references embedded in remote schemas. Validate local JSON Schema references without network requests. Do not silently omit unsupported items; show a diagnostic reason.
- Preserve exact-schema digests for authorization and distinguish identity from grant/review revisions. Never automatically retry ambiguous mutations.
- Retain GitHub REST alongside V1 until grant migration is verified. No changes to real credentials, endpoint policy, or current checkpoint data in Phase 1.
- Preserve original server errors, structured data, and supported content; redact credentials and treat connector content as untrusted data. Prompt context uses actual configured context, not fixed tool counts.
- SDK dependency versions and clean install must be proven; no dependency upgrade by guesswork. Preserve the current transport until equivalent endpoint security and approval behavior have tests.

## Review focus
- Optional/nullable, list and nested model schemas must survive discovery including local references.
- Reconnection or description revision must not orphan a tool's stable identity; changed argument schema must invalidate stale authorization.
- A malicious or misleading annotation must not give an ungranted tool dispatch authority.
- Pagination and repeated session calls must avoid rediscovery per request; neither duplicate identifiers nor invalid schemas may be silently lost.
- Server error and structured result must remain distinguishable, including large results; never repeat a write after unknown acknowledgment.

## Task 1: Contract test and SDK compatibility spike

**Files:** Create `tests/fixtures/engine_v2_fastmcp.py`, `tests/test_engine_v2_mcp_contract.py`; later `engine_v2/mcp_session.py` and `engine_v2/__init__.py`.

**Interfaces:** `McpSession(session: ClientSession)` wraps an already initialized, owned SDK session. `async discover() -> list[dict]`, `async invoke(name: str, arguments: dict) -> dict`. Separate lifecycle context managers own the transport and SDK session in the same async task.

- [ ] Write a real FastMCP fixture exposing scalar, optional nullable string, list strings, nested Pydantic model, unannotated tool, explicit read-only tool and structured result/error tool. Test both stdio and loopback Streamable HTTP (test fixtures only).
- [ ] Write tests for complete discovery and unchanged inputSchema, list argument round-trip, error text and structuredContent, and repeated calls on one already initialized session. Run tests before implementing the wrapper; observe missing implementation/behavior.
- [ ] Implement the adapter with the installed official SDK; paginate `list_tools` until no nextCursor; surface duplicate or malformed page diagnostics, preserve full schema, serialize MCP result content and structuredContent without interpreting them as instructions.
- [ ] Verify red→green on real contract tests. Record actual requests/session reuse, SDK version, transport and failure evidence. Run repository checks with the candidate dependencies installed in an isolated environment. Do not switch production transport.
- [ ] Commit only after tests and dependency compatibility are independently verified.

## Task 2: Stable catalog and risk model

**Files:** Create `engine_v2/catalog.py`; `tests/test_engine_v2_catalog.py`.

**Interfaces:** `classify_risk(annotations: dict | None, reviewed_override: str | None = None) -> str` returns `read` or `approval_required`; `normalize_catalog(server_id: str, tools: list[dict]) -> Catalog` returns tool records and explicit rejection diagnostics; each record has stable alias, server identity, original name, description, unchanged input schema and digest. Missing annotation and malformed risk inputs fail closed. Stable alias is provider identity plus safe tool name; deterministic collision handling is explicit; grants bind identity and reviewed schema, not alias alone.

- [ ] Test nullable/list/nested schemas retained verbatim; no name allowlist. Test tool names that normalize to collisions, same tool after description change and reconnect, different schema digest after argument change, malformed or external references diagnosed. Test missing annotation and destructive hint approval; test an explicit reviewed override.
- [ ] Run test and confirm expected failures.
- [ ] Implement stable identities, catalog normalization, validation via jsonschema using offline local references, risk classification, and rejection diagnostics. Avoid new dependency if already provided by verified SDK dependency lock.
- [ ] Run all catalog and real MCP contract tests. Review no untrusted annotations can enable ungranted dispatch.

## Task 3: Invocation authorization boundary

**Files:** Create `engine_v2/authorization.py`; `tests/test_engine_v2_authorization.py`.

**Interfaces:** `authorize(tool: ToolRecord, grant: ReviewedGrant | None, args: dict, approval: ApprovalReceipt | None = None) -> Decision`; binding includes project id, server/tool identity, schema digest, effective risk, exact canonical argument digest and approval state. This pure decision boundary does not dispatch writes.

- [ ] Test absent or revoked grant denied even with readOnlyHint; changed schema denied; malformed args rejected using full JSON Schema; cross-project approval denied; unknown/write returns approval_required absent an exact valid approval; argument changes invalidate exact approval.
- [ ] Run red tests, implement a fail-closed decision function, run green tests and integration tests through the SDK fixture.
- [ ] Review against existing `mcp_write.py` and `agent_ledger.py`: production integration in a later phase must reuse the database's atomic claim, never a standalone receipt as proof of execution.

## Task 4: Phase 1 evidence and dependency gate

**Files:** Modify `docs/roadmap.md` only with verified results; add an isolated dependency lock after successful clean-install compatibility verification, with the runtime lock unchanged until activation is ready.

- [ ] Run original repository check suite and new contract suite; report skipped/unavailable checks by name.
- [ ] Run standards/spec code review, compare the diff to this plan, fix findings and rerun.
- [ ] Record the exact Git revision, SDK versions, genuine contract results and remaining gaps. Open a draft PR only when verified; no merging or release.

## Subsequent phases (separate vertical slices)

2. Connect V2 registry to additive project grants, dry-run migration and diagnostics UI; preserve current endpoint/SSRF, credentials and revocation behavior; implement token-aware discovery and selectable tools with a model-visible search tool. Derive schema budgets from actual context capacity; measure tokens with real catalogs before choosing a ratio.
3. Add the minimal LangGraph model↔tools loop, real tool-message persistence and single digest-bound execution wrapper. Preserve the existing Python, web, file, memory and artifact flows. No regex intent or category-wide breakers. Test progress detection, interruption, context and cancellation.
4. Add the new approval/checkpoint resume path and restart/redeploy tests. Resolve V1 pending approvals before any cutover. Read-only legacy run inspection remains available.
5. Use the existing UI and UI/UX Pro Max to surface actual discovery diagnostics, tool activity, approval and error states. Verify desktop/mobile, accessibility, browser and real local model with user-approved staging.
6. Replay redacted failed runs against both engines, measure actual catalog token and transport costs, run end-to-end tests and verify rollbacks. Only then request explicit V2 activation; no automatic release.
