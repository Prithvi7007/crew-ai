# CREW AI delivery map

Browser checks in the table below are prepared and pending execution; they have not passed locally.

## Current milestone: M0 — versioned working chat

The recovered MVP is the starting point, not a released product. The GitHub foundation adds build identity, connection retry, readable client code, pinned dependencies, CI, browser behavior tests, and deterministic release packaging.

| Capability | Implemented | Verification | Live deployment |
| --- | --- | --- | --- |
| Single-user authentication | Yes | API tests | Pending |
| Installed-model discovery and selection | Yes | API tests; browser checks use simulated models | Pending |
| Visible streaming and inference metrics | Yes | API tests; browser checks use simulated output | Pending |
| SQLite history and reload | Yes | API and browser checks | Pending |
| Version and revision in UI/API | Yes | API and browser checks | Pending |
| Retry after Ollama reconnects | Yes | Browser check | Pending |
| Smallest known model selected initially | Yes; all models stay selectable | Browser check | Pending |
| GitHub CI | Workflow prepared | Local equivalents first; hosted run pending repository access | Pending |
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
- Browser tests: two tests prepared; execution blocked because the workspace's Chromium wrapper has no executable and the Playwright browser download returns HTTP 403. Desktop/mobile visual and interaction verification remain pending.
- Hosted CI, repository settings, PR, VPS deployment, rollback rehearsal, and real-model chat through CREW AI: pending.
- The earlier live VPS diagnostic proved only Ollama model discovery, not a deployed CREW AI chat flow.

## Sequence after M0

- **M1: everyday chat.** Agree acceptance for Markdown/code rendering and conversation management, then implement complete flows.
- **M2: research.** Search returns attributable sources and the UI distinguishes retrieved evidence from model text.
- **M3: computation.** Python execution happens in an isolated worker with explicit resource boundaries and inspectable results.
- **Later:** decide file retrieval, agent orchestration, model benchmarking, and multi-user scope from demonstrated needs.

These are milestones, not claims of completion. Keep planned and implemented features distinct.

## Inherited MVP behavior to revisit

The recovered app accepts 2K–16K context, exposes 4K/8K/16K in the UI, requests at most 2K generated tokens, serializes inference per app worker, sends the most recent 40 messages, and uses a conservative byte-based context guard. These are existing MVP choices; they are not the final product specification. Measure the actual model, hardware, and latency before revising them.

## Current external prerequisites

- Private repository `Prithvi7007/crew-ai` has been created. Source upload and a foundation PR are in progress. The official ChatGPT Codex Connector is installed with all-repository access following explicit user approval; a source write to CREW AI succeeded.
- The `crew-ai` repository is not registered in the CREW bridge.
- The local GitHub CLI has no authenticated session.
- GitHub browser sign-in is complete. The official connector installation was verified on GitHub, and source API access was verified with the initial project README.
- The last approved VPS diagnostic found Ollama online with five model entries. CREW AI was not installed and port 8091 was unused at that time.

Access state can change; check it before making claims or releasing.
