# Engine V2 combined integration (Phases 3–5)
 
- Phase 3: use a single LangGraph prepare / model / tools / finalize loop, model-selected native functions, current reviewed connector catalog, context-budgeted schema exposure, existing web/Python/GitHub adapters, and no V1 routing or task classifiers.
- Phase 4: persist exact approvals and consume them just once alongside the durable tool ledger; checkpoint one tool at a time; reject incomplete/superseded grants, never replay a dispatch without an acknowledged receipt; retain run and evidence history.
- Phase 5: authenticated project catalog/review/revoke, migration preview, exact approval and opt-in UI. V1 remains the default. V2 needs explicit CREW_ENGINE=v2 and its runtime dependencies, then an explicit per-run selection.
- Verify with offline graph, authorization, storage, adapter and regression tests. Live model/connector/browser acceptance and release belong to Phase 6; no production changes or activation in this branch.
- Initial integration uses configured direct streamable-HTTP MCP connections; managed relay and custom Python plugin parity require separate compatibility validation. No V1 settings or grants are implicitly migrated.
