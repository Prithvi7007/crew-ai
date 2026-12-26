# BAI portable core

The closed, versioned Pydantic records in `contracts.py` describe run, capability,
artifact, evidence and event identities. They do not authorize any operation.
`ports.py` defines the narrow run-event persistence seam used by BAI's
`crew_run_events.SqliteRunEvents`, which operates inside the application-owned
transaction. The analysis run and operation ledger retain execution authority.

Each host must establish its own authenticated profile, actor, project,
permission version, model policy and data store. No adapter automatically
copies a database, invokes a connector, or falls back to a cloud model. An
independent host can implement the same port without importing the BAI web UI.
The synthetic second-host test demonstrates isolated scope and replay on two
stores, not a completed DSD integration. Model/capability/dispatch/artifact
adapters remain the existing runtime seams until a second real host justifies a
portable implementation.
