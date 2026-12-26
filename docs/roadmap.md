# BAI delivery and acceptance ledger

This is the current product delivery map. Historical CREW AI milestones, archived experiment evidence and implementation plans remain in [the preceding reviewed tree](https://github.com/Prithvi7007/crew-ai/tree/0f74d66e243e5df6946d5fa5c28e43c2158f5ff7/docs). Do not use them as current deployment instructions.

## Current production baseline

BAI v1.0.0, revision `0f74d66e243e5df6946d5fa5c28e43c2158f5ff7` (PR #102), was activated after main CI #308 and an isolated Standard/Smart qualification. Independent post-activation observation confirmed both profiles, 116 native bindings within the scoped validation set, 185 active primary grants, 10 primary direct connections, and eight exact HTTPS UI assets per profile. Four SQLite backups and a rollback rehearsal passed. No post-activation provider-job or inference reruns were made.

This records that release's verification, not perpetual health or complete coverage of every tool. Current user-reported issues with WhatsApp reply and response latency require independent reproduction and qualification.

| Product slice | Current architecture / evidence | Remaining check |
|---|---|---|
| Chat and UI | Durable V2 turns; responsive conversation, history, files, draft preservation, operation receipts | Verify actual deployed build, interaction and screenshots on changed UI |
| Memory and knowledge | Project-scoped recall, source provenance, knowledge files, editable memory | Measured recall accuracy and latency on controlled relevant tasks |
| Native MCP | Model-selected tools, live grants and exact approval; immutable receipts | Each changed integration needs isolated end-to-end verification; WhatsApp reply reported broken |
| Asynchronous provider operations | Reviewed job status and validated file custody; no duplicate mutation | Terminal state, authenticated download and isolation checks for changed wire adapters |
| Tasks and developer jobs | Persistent scoped runs; cancellation and explicit resume/retry | Keep existing integration consumers and historical checkpoint semantics |
| Runtime/deployment | Two isolated profiles, shared inference slot; immutable source and verified backups | Release-specific CI + actual model, provider and post-activation health |

## Consolidation and reliability

1. Remove superseded release documentation and experiment artifacts from the current source tree, retaining immutable history.
2. Inspect live and documented consumers of legacy execution paths and helper modules. Consolidate into Engine V2 by behavior while preserving saved checkpoints, data, active integrations and externally used compatibility APIs. Remove only confirmed obsolete code.
3. Reproduce and fix WhatsApp reply without sending real messages during tests; maintain exact operation approval and idempotent receipts.
4. Measure queue wait, prompt size, actual model time, repeated review calls and provider latency separately. Optimize verified bottlenecks; do not use arbitrary prompt-specific routing, fixed canned answers, or change the model/mode without consent.
5. Deepen operation custody and frontend state only with characterization tests and actual Standard/Smart qualification.

## Release gates

See [BAI v1.0](bai-v1.0.md), [live validation policy](live-validation-policy.md), and [deployment](../deploy/README.md).

Separate application regressions from actual model quality observations. A failed test remains evidence; no automatic reruns of live provider mutations. Qualification is isolated and uses synthetic data. Current main CI, byte-identical source, reviewed exact activation commands, quiesced backup and rollback verification are required before deployment.
