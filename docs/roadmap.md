# CREW AI delivery map

## Verified deployed baseline

The private gateway at https://ai.cadacrew.fun isv0.2.0, revision `7076ca65cc7e98c90707653251c347edbcaeda40`. Plugin status confirmed this identity and all five installed model aliases. Conversation search/rename/delete are deployed. Thisv0.3.0 branch is a source candidate; it has not been installed on the VPS or desktop.

| Capability | Evidence | Live state |
|---|---|---|
| Authentication, models, streaming, history, reconnect, metrics | Existing API and real Chromium checks; real model answers previously observed | Deployedv0.2.0 |
| Conversation search/rename/delete | PR #5 merged;37 baseline backend checks,16 Chromium cases,6 deterministic race checks; synthetic release persistence/cascade checks passed | Deployedv0.2.0 |
| Persistent Qwen4 development jobs | PR #4 and real feature work; observed65536 allocation; gateway never executes generated code | Deployed |
| Cached connection health and safe activity summaries | v0.3 source;13 independent probe checks plus3 shared activity/cancellation checks | Not deployed |
| Waiting/cancellable chat and visible development activity | v0.3 source;8 client race checks plus real-browser cases in current PR CI | Not deployed |
| Windows stopped-task recovery and restore | Native disposable Task Scheduler script in current PR CI; user confirmed failure restart is absent | Not installed on desktop |
| Markdown/code presentation | Next everyday-use slice | Not implemented |
| Files/retrieval, attributable research and isolated computation | Following product slices | Not implemented |
| Integrated development lab and multi-user capacity | Follow useful work and measured capacity | Not implemented |

## Current slice: reliability

See [v0.3 specification](v0.3-reliability.md), [Qwen contribution/evidence](qwen4/v03-health-evidence.md), and [Windows recovery](../deploy/windows/README.md).

The app distinguishes gateway reachability, upstream connection failure, an empty model list, active inference and waiting requests. Probe timeout is3seconds, probe caching is5seconds, and visible browser refresh is5seconds. Activity is read fresh independently of the cached probe. A failed probe cannot identify which desktop/SSH/Ollama part stopped.

Development jobs stay persistent. Waiting chat stays attached to its browser HTTP stream and is cancelled on disconnect; uncertain running development jobs become interrupted on restart. Cancellation does not discard an already committed turn. The list displays submission order; waiting chat can precede coding jobs not yet selected by their worker. No extra inference slot or automatic replay of uncertain generation is introduced.

Local backend/client checks pass. Local Chromium download is blocked by403 and the installed launcher has no browser binary. Windows execution is unavailable locally. Use the exact current PR head's Linux/browser and native Windows CI results. These tests simulate inference or use disposable tasks; desktop installation, real disruption, reboot/login and public release checks remain distinct evidence.

## Delivery and remaining work

1. Reviewv0.3 source, Qwen provenance, CI and recovery/restore behavior.
2. After merge, prepare the pinned release with source/data backups and exact deployment commands. The bridge root broker requires exact-command review; source development does not.
3. Install the reviewed Windows tooling under the task owner's account and prove stopped-task, network and reboot/login recovery using task state and the VPS model list. The original stop reason remains unknown; the user-confirmed unlimited task duration rules out the72-hour-limit hypothesis.
4. Continue with Markdown/code presentation, then project files, sourced research and isolated Python. Keep using Qwen for scoped real changes with independent tests and human review.

## Settings preserved

Browser chat retains2K–16K context,2K output,40 recent messages and its conservative byte guard. Development jobs default to65536 context and8192 output; requests up to125000 are supported but125000 has not been verified as a live allocation. Changes to these product choices require discussion and measurements. Input is never padded.

Keep FastAPI, SQLite, plain JavaScript, one worker, current authentication and existing Open WebUI. Model routing, hardware and separate user identities remain later decisions.
