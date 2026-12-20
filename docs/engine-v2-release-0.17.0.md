# CREW AI 0.17.0 — Engine V2 opt-in release candidate

## Scope

Engine V2 is enabled only when the operator sets `CREW_ENGINE=v2` and its separately pinned runtime dependencies are installed from `requirements-engine-v2.txt`. Ordinary new runs remain Engine V1 unless the user explicitly opts into V2. Existing V1 settings and grants are not silently promoted to V2; reviewed V2 connector permissions remain project-scoped. Disabling V2 stops new V2 use; it is not an automatic engine substitution for a frozen V2 run or pending operation. An uncertain external mutation must not be replayed.

The release retains the existing gateway, loopback listener, service account, inference provider, private data directory, and public routing configuration. No automatic deployment is triggered by this release-preparation PR.

## Verification record

Source baseline: merged PR #76, `2c62f9a3a78e548b65839a44feda8d0f3b1e4509`, with an identical tree to tested candidate `02558a1df183db9c857c466598a9de9e93b8e1de`.

- Offline regression: 631 passed, 43 skipped, 57 deselected, 35 subtests passed (Bridge job `739f0f7c66854ec39ebd9d28a6aea824`).
- Phase 6 staged live Qwen and synthetic connector: real model-selected read/write, exact interruption, durable restart/resume, rejection and lost acknowledgement.
- Phase 7 isolated Chromium acceptance: real UI assets and ASGI API, synthetic model and connector, reviewed tool permissions, mobile approval dialog, reload and single dispatch; actual local Bridge read-only SDK dispatch separately passed.
- Phase 8 isolated real loopback Uvicorn HTTP acceptance passed with authentication, origin rejection, default-off selection, restart, and no replay (job `cbd50b8c2f4e8fd5eef6e2d3534c766a`; synthetic model and connector).
- Authenticated real GitHub read-only MCP acceptance passed after preserving embedded inline text resources: exact immutable file content and blob hash reached model context, one acknowledged durable receipt; dedicated token removed (job `b5fbc437f3071e1d4b9433c6d0cb517d`). Native project-scoped GitHub read and denied out-of-scope access passed separately. Deterministic model selection isolates the real connector; production OAuth is not established by that test.

Read-only production preflight, 2026-12-20 (job `b1706ecc2de06f0179372c773ecba4d6`): CREW AI 0.16.1 at `e56e05d1e5ef3ea2c83f542f8d8d3937b4136cda`, systemd `crew-ai.service`, one local worker on 127.0.0.1:8091, Betelgeuse ready, inference idle and queue empty at that instant. Both application database and graph checkpoint database exist. About 8.1 GB free at preflight; recheck before activation. GitHub OAuth configuration keys are present, but OAuth login was not exercised. HTTPS origin was not available from the configured CREW_AI_ORIGIN, so public TLS remains unverified. No production change was performed.

## Controlled activation checklist

1. Merge the release-preparation PR; verify exact main revision, successful hosted CI, package hash and manifest using the repository's package procedure. Build and install a fresh **revision-specific** virtual environment with the V2 dependency manifest; do not modify the current production environment. Verify package manifest and dependencies and rehearse the candidate without production credentials or database.
2. Confirm production identity, free space, healthy prior build, no active or queued inference/development/background work and no unresolved approval that would be disrupted. Obtain explicit approval for the exact production activation and rollback command. Production release is a separate decision from code merge.
3. During a reviewed idle window stop only CREW AI. Preserve the previous revision and exact existing unit/configuration. Take consistent private backups of the application SQLite database and its sibling `.graph.sqlite3` using SQLite's backup API, including WAL-backed data; check integrity and both backups. Preserve existing private connector credential stores in place; do not log, transfer or rotate credentials. Abort before activation if backups or checks fail.
4. Atomically point the service at the verified new revision and enable V2 availability with `CREW_ENGINE=v2`. Keep the standard engine selector on V1 by default. Do not change inference endpoints, other services, network exposure, or OAuth configuration. Start only CREW AI.
5. Confirm authenticated status reports 0.17.0 and the exact merged revision; production health and model discovery succeed; Engine V2 status is enabled/available with default V1. Confirm history is accessible without logging contents. Run explicitly approved minimal synthetic V1 and V2 chats with tools off, no production project memory capture, and inspect receipts without exposing history or credentials. Verify public HTTPS using its actual existing hostname and authentication before claiming public rollout success; GitHub OAuth requires a separate operator-confirmed login/reconnect test if needed.
6. If any activation check fails, stop the candidate safely. Restore the prior revision, original service configuration and both compatible database backups from the idle window; start and verify the previous build and history. Avoid overwriting post-activation user work: isolate the window and preserve any candidate data generated after activation before rollback. Report actual results and any incomplete gate.

Production must remain untouched while this PR is under review. A successful isolated test or code merge is not a production release.
