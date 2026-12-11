# CREW AI delivery map

## Verified deployed baseline

The private gateway at https://ai.cadacrew.fun is v0.3.0, revision `9017c36a0250ee69bcf6ff1e007bf7b499aca39b`. Plugin status confirms connectivity and all five model aliases. PR #7 merged Markdown presentation; v0.4.0 release metadata and exact-revision CI are pending. The desktop recovery installer remains unverified on the user's computer.

| Capability | Evidence | Live state |
|---|---|---|
| Authentication, models, streaming, history, reconnect, metrics | Existing API and real Chromium checks; real model answers previously observed | Deployed v0.3.0 |
| Conversation search/rename/delete | PR #5 merged;37 baseline backend checks,16 Chromium cases,6 deterministic race checks; synthetic release persistence/cascade checks passed | Deployed v0.3.0 |
| Persistent Qwen4 development jobs | PR #4 and real feature work; observed65536 allocation; gateway never executes generated code | Deployed |
| Cached connection health and safe activity summaries | PR #6 merged and deployed; probe and shared activity checks passed | Deployed v0.3.0 |
| Waiting/cancellable chat and visible development activity | PR #6 merged and deployed; client race and Chromium checks passed | Deployed v0.3.0 |
| Windows stopped-task recovery and restore | Native disposable Task Scheduler script in current PR CI; user confirmed failure restart is absent | Not installed on desktop |
| Markdown/code presentation | PR #7 merged; PR CI run 48694909447 passed; release metadata CI pending | Not deployed |
| Files/retrieval, attributable research and isolated computation | Following product slices | Not implemented |
| Integrated development lab and multi-user capacity | Follow useful work and measured capacity | Not implemented |

## Previous slice: reliability

See [v0.3 specification](v0.3-reliability.md), [Qwen contribution/evidence](qwen4/v03-health-evidence.md), and [Windows recovery](../deploy/windows/README.md).

The app distinguishes gateway reachability, upstream connection failure, an empty model list, active inference and waiting requests. Probe timeout is3seconds, probe caching is5seconds, and visible browser refresh is5seconds. Activity is read fresh independently of the cached probe. A failed probe cannot identify which desktop/SSH/Ollama part stopped.

Development jobs stay persistent. Waiting chat stays attached to its browser HTTP stream and is cancelled on disconnect; uncertain running development jobs become interrupted on restart. Cancellation does not discard an already committed turn. The list displays submission order; waiting chat can precede coding jobs not yet selected by their worker. No extra inference slot or automatic replay of uncertain generation is introduced.

Local backend/client checks pass. Local Chromium download is blocked by403 and the installed launcher has no browser binary. Windows execution is unavailable locally. Use the exact current PR head's Linux/browser and native Windows CI results. These tests simulate inference or use disposable tasks; desktop installation, real disruption, reboot/login and public release checks remain distinct evidence.

## Delivery and remaining work

1. Verify v0.4.0 release metadata and exact-revision CI, then prepare pinned release commands with source/data backups and rollback. Root broker execution requires exact-command approval.
2. Install the reviewed Windows tooling under the task owner's account and verify stopped-task, network and reboot/login recovery. The original stop reason remains unknown.
3. Continue with project files, sourced research and isolated Python. Keep using Qwen for scoped real changes with independent tests and human review.


## Settings preserved

Browser chat retains2K–16K context,2K output,40 recent messages and its conservative byte guard. Development jobs default to65536 context and8192 output; requests up to125000 are supported but125000 has not been verified as a live allocation. Changes to these product choices require discussion and measurements. Input is never padded.

Keep FastAPI, SQLite, plain JavaScript, one worker, current authentication and existing Open WebUI. Model routing, hardware and separate user identities remain later decisions.
