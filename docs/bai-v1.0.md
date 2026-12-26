# BAI v1.0

BAI is the next coordinated release of CREW AI. The existing single-user, two-profile deployment model and internal compatibility identifiers remain intact.

## Architecture

- Scoped, durable turns, objectives, run events and verified operation receipts in the existing Engine V2 runtime.
- Native model-selected MCP tools, exact reviewed connector and schema bindings, operation-specific approval and deterministic provider status reconciliation. Standard and Smart select the requested inference mode; neither grants extra permissions.
- Scoped conversation continuity and knowledge-file retrieval, with evidence-based answers and observable uncertainty. No fabricated execution results.
- Receipt-backed artifacts and authenticated downloads. Embedded resources, reviewed provider exports, reviewed opaque asset references and typed Markdown are supported through explicit contracts. A file link is only offered after bytes are verified. Provider contracts must be privately enrolled against current scope and tool reviews; discovery does not grant access.
- A responsive conversation shell with history, files, activity, tasks, tool access, preferences, light/dark themes and explicit model mode controls.

## Verify and deploy

Run `make check` and `make browser` against the immutable release. Locally simulated provider tests are not a substitute for live model/tool qualification. Before activation, verify actual Standard and Smart inference, external operations, authenticated byte custody, isolated profile permissions, responsive browser behavior and current native binding parity. Keep operational receipts private.

Follow [the deployment procedure](../deploy/README.md) and [private profiles](../deploy/private-profiles.md). Quiesce both profiles and the shared inference lock, create four verified SQLite backups, and rehearse the additive migration with `scripts/v1_migration_check.py` on disposable copies before switching the release. Keep the prior immutable revision and preserve live state. Check production health and permissions after startup; roll back the coordinated release if verification fails. Never replace user state with a stale backup after accepting new activity.

See [provider export contracts](provider-export-contracts.md) for explicit operator enrollment and security boundaries. No private service endpoints, credentials, production enrollment records or acceptance receipts belong in this repository.
