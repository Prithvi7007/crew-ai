# CREW AI delivery map

Hosted verification is available on [foundation PR #1](https://github.com/Prithvi7007/crew-ai/pull/1). The baseline application passed 5 backend tests and 2 real-Chromium flow tests in CI run 47857517896 (source commit 83460e3e9d55eacd5b3c9c34887cb9d96311f420). Model responses in those browser tests are simulated. Use the current PR checks as the source of truth for later commits.

## Current milestone: M0 — versioned working chat

The recovered MVP has become the first verified private VPS release, v0.1.0 at application commit `fbc9db8`. Human visual review and public HTTPS routing remain pending. The GitHub foundation adds build identity, connection retry, readable client code, pinned dependencies, CI, browser behavior tests, and deterministic release packaging.

| Capability | Implemented | Verification | Live deployment |
| --- | --- | --- | --- |
| Single-user authentication | Yes | API tests | Authenticated live API verified |
| Installed-model discovery and selection | Yes | API tests; browser checks use simulated models | Live discovery and smallest-model generation verified; UI review pending |
| Visible streaming and inference metrics | Yes | API tests; browser checks use simulated output | Real Qwen 3.5 9B response and metrics verified |
| SQLite history and reload | Yes | API and browser checks | Live saved-history API matches streamed answer; live UI review pending |
| Version and revision in UI/API | Yes | API and browser checks | Running API revision verified; live UI review pending |
| Retry after Ollama reconnects | Yes | Browser check | Pending |
| Smallest known model selected initially | Yes; all models stay selectable | Browser check | Pending |
| GitHub CI | Yes | Hosted backend, browser, syntax, and package checks passed; see current PR checks | Not a deployment |
| Release package with commit and SHA-256 | Yes | Package reproducibility and manifest verification | Pending |
| Rich Markdown/code rendering | Planned | Not implemented | No |
| Web search with source links | Planned | Not implemented | No |
| Isolated Python execution | Planned | Not implemented | No |
| File upload and retrieval | Proposed future scope | Not implemented | No |
| Multi-user access and agent orchestration | Future decisions | Not implemented | No |

## Acceptance for M0

1. A dedicated private GitHub repository contains the source and a reviewable foundation PR.
2. Backend tests, desktop/mobile browser flows, and JavaScript syntax pass on the PR commit.
3. The release package records the exact version and commit; rebuilding that commit yields the same package digest.
4. A reviewed release runs on the VPS and visibly identifies that commit.
5. A real installed model completes a streamed answer, its history survives refresh, and measured inference metrics are displayed.
6. Tunnel loss is reported clearly; connection retry preserves the user's draft.
7. The previous running release and SQLite database are available for rollback. Restoring a prior schema requires its compatible database backup.

## Verification ledger — 2026-12-07

- Backend behavior: 5 tests passed locally. JavaScript syntax, dependency consistency, and whitespace checks passed.
- Browser behavior: 2 Chromium tests passed on GitHub Actions, covering desktop chat/history/build identity and mobile reconnect/draft preservation. They use a running app with a simulated Ollama server. The local workspace could not install Chromium; hosted CI supplied the browser execution. Human visual review remains a separate check.
- Private repository and foundation PR #1: created. Hosted CI passed on the baseline application commit. Branch protection is unconfigured. The first private VPS deployment and real-model streaming/history checks passed; human visual review and future update/previous-release rollback work remain pending.
- The original VPS diagnostic proved only model discovery. The approved installation subsequently verified authenticated CREW AI build identity, a real Qwen 3.5 9B stream, and matching persisted history. Evidence is in `deploy/evidence/v0.1.0-fbc9db8.json`.

## Sequence after M0

- **M1: everyday chat.** Agree acceptance for Markdown/code rendering and conversation management, then implement complete flows.
- **M2: research.** Search returns attributable sources and the UI distinguishes retrieved evidence from model text.
- **M3: computation.** Python execution happens in an isolated worker with explicit resource boundaries and inspectable results.
- **Later:** decide file retrieval, agent orchestration, model benchmarking, and multi-user scope from demonstrated needs.

These are milestones, not claims of completion. Keep planned and implemented features distinct.

## Inherited MVP behavior to revisit

The recovered app accepts 2K–16K context, exposes 4K/8K/16K in the UI, requests at most 2K generated tokens, serializes inference per app worker, sends the most recent 40 messages, and uses a conservative byte-based context guard. These are existing MVP choices; they are not the final product specification. Measure the actual model, hardware, and latency before revising them.

## Current external prerequisites

- Private repository `Prithvi7007/crew-ai` has been created. The foundation source is uploaded and PR #1 is open. The official ChatGPT Codex Connector is installed with all-repository access following explicit user approval; a source write to CREW AI succeeded.
- The `crew-ai` repository is not registered in the CREW bridge.
- The local GitHub CLI has no authenticated session.
- GitHub browser sign-in is complete. The official connector installation was verified on GitHub, and source API access was verified with the initial project README.
- The approved first installation now runs CREW AI privately at port 8091 and has verified a real Qwen 3.5 9B response and persisted history. Credentials remain on the VPS; no password is recorded in Git.

Access state can change; check it before making claims or releasing.
