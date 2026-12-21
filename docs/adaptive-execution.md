# V0.18.7 adaptive execution (Engine V2)

The deployed V0.18.6 answer synthesis and backend-owned links remain the design.
Remove the V2 32-tool-round, two-stalled-round, 24-answer-section and eight-links-per-source caps. V2 tracks canonical attempted actions (transport IDs excluded), unique evidence and diagnostics, and acknowledged approved operations in its checkpoint. No new state means execution stops; novel exploration or repair can continue within resources. This is an observable proxy, not a proof of semantic progress.

The selected model context and output allocation remain real resource boundaries. V2 compacts oversized results when actual context pressure requires it, not at a fixed per-result size. If retained messages and tools no longer fit, V2 finalizes available evidence and reports context exhaustion rather than losing the answer. The graph's recursion protection derives from requested context and retained tool-call metadata, not a fixed number of rounds. Repeated synthesis feedback terminates repair; distinct feedback may be retried without tool replay. Section count is bounded by the selected model output budget, not an independent count.

Per-operation reviewed grants, exact write approvals, unknown mutation reconciliation, provider watchdogs, connector payload constraints, sandbox/workspace limits, and explicit context settings remain. Legacy V1 bounded compatibility mode is unchanged; this policy is for active V2, not unrestricted server execution.

Acceptance: tests for novel/repeated actions, repeated labels, checkpoint resume, approved writes, context exhaustion with receipts, and answers beyond the former section ceiling. Run the entire existing v0.18.6 live Qwen4/Exa/FlightMapWorld/memory/browser/tasks/isolation suite without weakened assertions, plus an actual-model sequential tool traversal beyond 32 calls.
