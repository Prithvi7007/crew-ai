# CREW AI v0.23: native graph and shared skills

## Runtime
The active graph is prepare → model → tools / approval → model → assess → finalize. The model selects reviewed schemas and derives follow-up calls from current receipts. There is no mandatory intent classifier, literal source-span contract, or planner admission step. Exact user JSON invocation remains an explicit opt-in. Approval digests, grant and connector revisions, durable operations, deduplication, asynchronous monitoring, and source evidence remain authoritative. A same-connector state change invalidates earlier cached reads. Old interrupted V2 graph checkpoints require a new run after reconciling any prior receipts; historical conversations remain readable.

The former planner implementation and planner-only unit assertions were retired, not marked as passing. Their behavioral boundaries are covered by the native graph/approval/receipt tests and the frozen natural-language holdout of seven cases in both Qwen4 modes. Historical model observer tests preserve their malformed-catalog negative assertions using a static v0.22 packet fixture instead of importing the removed planner.

## Shared Skill Engine
The standalone Python module and registry format are reusable by other Python clients (including a future DSD adapter). A skill package uses Agent Skills-style YAML frontmatter (name and description) and Markdown instructions. Operator-installed packages are addressed by name/version, pinned by SHA-256 of all files, and enabled per project via registry.json. CREW_SKILL_ROOT optionally points to a separately trusted installation directory. An operator can prepare a new package by copying its versioned directory, calculating skill_engine.package_digest(path), and adding an explicit enabled index entry. Updates require a new reviewed digest, rather than silent replacement. No skill grants connector access, executes scripts, or fetches remote resources. Auto mode exposes metadata; the model chooses when to activate and read textual references. Activation records version/digest evidence. DSD integration and a graphical installer are not part of this release.

## Design
Graphite and cool periwinkle replace the previous mint brand. Chrome uses floating capsule controls, translucent rim-lit layers, and stable text/receipt content. The existing Settings → Appearance → Reduce transparency preference remains supported, including system accessibility fallbacks. This is a Liquid Glass-inspired browser treatment, not native Apple optical refraction. Existing dialogs and actions retain their semantics.

## Validation
The holdout contract is validation/native_skill_holdout.json. The runner exercises actual provider transport and actual LangGraph/model/dispatch/approval/monitor/assessment nodes using synthetic reviewed MCP adapters (not live external provider APIs). It records each mode and receipt, and cannot pass after a failed case. The production system must not be changed unless the agreed acceptance gates pass.

## Interface
The model picker, inference activity, background runs and scheduled tasks display M3 for the configured Qwen4 model, without changing provider IDs or inference settings. Interactive runs render a live, expandable timeline of public workflow milestones and observed generation status; no reasoning text is exposed. The Liquid Glass-inspired theme uses graphite and periwinkle with a solid-surface accessibility fallback.
