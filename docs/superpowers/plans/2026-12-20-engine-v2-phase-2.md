# Engine V2 Phase 2 — project registry, migration preview and tool exposure

**Goal:** Implement the additive, project-scoped registry foundation and a context-budgeted model catalog, without wiring V2 to the active application.

**Base:** merged Phase 1 (PR #71), main 30015f13e153851be6b8450b86755447fe13a69d; feature/engine-v2-registry.

**Constraints:** no production changes, no runtime dependency changes, no V1 DB migration or grant edits, no automatic grant transfer, no active HTTP routes or dispatch. Use approved Phase 1 authorization data. Credentials and connection endpoint policy stay with the trusted existing connector owner. All phase 2 calls operate on synthetic or caller-owned DBs.

## Tasks
1. Project grant store: test additive idempotent schema against a SQLite projects table; compare-and-swap explicit reviews/revocation; project isolation, missing project, stale schema, stale connector revision; old approval revision invalidated. Implement a stdlib-only persistence seam with a single grant data model.
2. Registry and migration preview: test intersection of current validated catalog, connector identity revision and current active project grant; diagnostics for stale, missing, ambiguous and cross-project direct reviews; dry-run V1 exact-key read migration only, no automatic migration of unknown risk or writes; preserve existing V1 project settings. Implement a pure snapshot adapter and preview; new grant decisions require explicit review.
3. Dynamic exposure: test all tools fit, overflow ranked by optional semantic score or deterministic lexical fallback against full tool metadata, exact serialized schema bytes under caller-supplied remaining budget, tool_search only when possible, no hidden count limit, no ungranted tool exposure. Implement selection and safe search response contract. Actual token/model measurements and embedding index integration remain pending; no fixed new product limits.
4. Independent standards/spec review and regression verification. Record gaps; draft PR only. Real endpoint ownership, clean SDK installation, actual migration/app UI, model binding, durable atomic execution and LangGraph continuation are separate integration gates.

### Review focus
- Direct V1 read descriptors are globally visible; old direct review owner must match the selected project before considering migration.
- Stale grant revisions and changed connector credentials cannot authorize even the same tool/schema.
- A changed live risk is not permission to retain an old read grant.
- Full schema descriptions must survive exposure; oversized schemas cannot silently exceed the budget.
- No migration preview ever writes, enables, or applies a permission. Unknown or approval-only V1 grants require explicit review.
