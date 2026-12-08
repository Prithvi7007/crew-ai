# CREW AI delivery map

## Current state —2026-12-08

The private chat gateway is running at https://ai.cadacrew.fun, version0.1.1, revision f7bfce99e51acf6ad2052e1e7ac3e0e336672a5b. The reviewed gateway update preserved the previous source/environment and backed up SQLite, then verified authenticated local/public status, unauthenticated rejection, developer capabilities and installed-model metadata. This is a deployed runtime subset identified by its pinned source commit; it is not a claim that an unmerged PR has merged.

| Capability | Implementation and verification | Live state |
|---|---|---|
| Authentication, installed models, streaming, history, build identity, reconnect and draft preservation | Existing API checks and real Chromium flows with a simulated inference server | Deployed gateway; real model answers already observed |
| Persistent Qwen4 development jobs | PR #4: enqueue, poll, cancel, idempotent retries, restart recovery, immutable revisions and observed context metrics;19 backend/updater checks | Deployed at pinned revision above |
| Real local-model feature development | Local LLM Lab used actual CREW AI files; recorded exact proposals, repair feedback and measured allocation | Four completed jobs each verified65536 allocated context; see evidence |
| Conversation search/rename/delete | PR #5,v0.2.0: 37 backend checks and16 Chromium cases; review corrections applied, see current PR checks | Feature branch only; not deployed |
| Immutable source package and digest | CI builds checked-out source with a revision/per-file manifest and ZIP checksum | Packages are evidence, not deployment |
| Rich Markdown and code rendering | Planned next everyday-chat slice | Not implemented |
| Web research with source links | Planned research milestone | Not implemented |
| Isolated Python execution | Planned computation milestone | Not implemented |
| Upload/retrieval, multi-user access and agent orchestration | Future scope decisions | Not implemented |

## Everyday-chat slice acceptance

Conversation management must work through authenticated endpoints and the browser: literal case-insensitive title/message search, stable ordering and capped results, persisted rename, cascade delete with named confirmation, safe literal titles, recoverable errors, preserved drafts/query state, and usable desktop/mobile dialogs. The branch currently checks390/412/640/720px widths, slow/out-of-order search responses, pending submissions, Unicode text and post-commit history refresh failures. All validation claims must identify the commit/checks that actually ran. Model completions, mocked inference, human review and deployment remain separate evidence.

Qwen requests and original outputs are in [conversation development evidence](qwen4/conversation-management-evidence.md). Every proposed code replacement is checked for one exact source match. Generated code is never executed by the gateway; reviewed code is applied locally and independently checked. Subsequent manual corrections, if any, must be recorded separately from model edits.

## Delivery sequence

1. Merge the reviewed gateway source PR #4 when accepted. The approved runtime is already deployed.
2. Review the current verification and source of PR #5; keep it stacked on PR #4 until the base is merged, then retarget to main. Do not merge or release it automatically.
3. Prepare the exact reviewed feature release, preserve the running source/data and use the bridge's root-command approval workflow for a live update. Verify status, authentication, real UI behavior and rollback evidence after release.
4. Continue with Markdown/code presentation as the next complete everyday-chat slice, followed by attributable research and isolated computation.

## Measured settings and limits

Browser chat retains its inherited2K–16K context range,2K output budget,40 recent messages, serial inference and conservative byte guard. Developer jobs have independent settings: Qwen4 default65536 context, selectable up to125000, default8192 output tokens. Declared model limits do not prove memory capacity; completed job metrics report observed allocation.125000 has not been established as a successful live allocation. No padded prompts are used.

Conversation search validates a200-character normalized query and returns up to200 matches; renamed titles allow1–120 trimmed Unicode characters. These are the current input/display choices for this new feature, documented for later adjustment.

## Access and release notes

Source writes and CI use the GitHub connector. The local GitHub CLI is unauthenticated; the crew-ai alias is not registered in the CREW source bridge. The bridge's separate exact-command broker performed the approved root update. Existing Open WebUI, Nginx, DNS and desktop Ollama settings were preserved. Credentials, chat databases and private environment backups remain on the host and outside source control.
