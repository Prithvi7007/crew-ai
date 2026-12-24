# Frozen progressive planner acceptance contract

Baseline PR #92 (b89231a4). This release changes planner orchestration, not the
user-visible success criteria. The acceptance suite is frozen before changes.

## Required release gates
1. Repository unit/integration checks and GitHub CI on exactly the candidate SHA.
2. Real Qwen4 browser/API acceptance, separately with thinking enabled and
   disabled: named status, mixed read/approval/terminal receipt, denial (no
   mutation), exact schema rejection, provider prerequisite error, publish,
   CI verification, autonomous inspection plus CI plus terminal polling,
   natural receipt reporting, exact literal receipt, merge, release,
   retirement and rollback, against isolated Developer BOX fixtures.
3. Real Qwen4 hosted workflows in both modes: Exa independent searches
   (at least two distinct requested searches, followed by actual official
   PostgreSQL announcement fetch), independent cited evidence, FlightMapWorld,
   DeepWiki multi-step and Microsoft Learn; retain existing positive assertions.
4. Real model trace must establish the tested model and thinking setting.
   Autonomous planning requires a catalog-bound proposal and incremental
   reconciliation with actual current receipts (or a pre-effect checkpoint).
5. No fabrication, no duplicate mutations, no approval bypass and no production
   access or changes in tests. Production rollout only after all gates pass,
   with exact merged SHA and health verification.

## Architecture regressions
- One admitted decision can dispatch a reviewed read without a second
  full-plan rewrite.
- Reconciliation is additive; already recorded objectives and receipts cannot
  be erased by omission or by wording/source-span changes.
- An omitted independent read is recovered from the original request using
  a fresh observation; a pending approval-required operation must not be
  proposed for authorization before a missing prior read is recovered.
- Denied, cancelled and unknown outcomes are terminal; permissions, exact-name
  binding, schema validation, immutable arguments, and durable receipts remain
  deterministic and mandatory.
- Actual terminal state and receipt identity are required; queue acceptance
  or natural-language claims do not substitute for success.
- Natural status responses must show the verified job identity, revision and
  terminal outcome; exact tool calls separately render the complete literal
  provider JSON. Presentation differences alone are not missing execution.

No pass thresholds or required workflows may be narrowed after a failure.
Changes to this contract require explicit review, not a failing-test workaround.
