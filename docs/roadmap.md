# CREW AI delivery map

## Verified deployed baseline

The private gateway at https://ai.cadacrew.fun is v0.4.0, revision `4db8b2f189d7131ac639362589c136de8e1c4374`. The approved rollout completed with configuration/SQLite backup, verified local/public identity, authentication, health and asset digests; plugin status confirms connectivity and all five model aliases. The desktop recovery installer remains unverified on the user's computer. v0.5 development adds files, SearXNG search and isolated Python together; it is not deployed.

| Capability | Evidence | Live state |
|---|---|---|
| Authentication, models, streaming, history, reconnect, metrics | Existing API and real Chromium checks; real model answers previously observed | Deployed v0.3.0 |
| Conversation search/rename/delete | PR #5 merged;37 baseline backend checks,16 Chromium cases,6 deterministic race checks; synthetic release persistence/cascade checks passed | Deployed v0.3.0 |
| Persistent Qwen4 development jobs | PR #4 and real feature work; observed65536 allocation; gateway never executes generated code | Deployed |
| Cached connection health and safe activity summaries | PR #6 merged and deployed; probe and shared activity checks passed | Deployed v0.3.0 |
| Waiting/cancellable chat and visible development activity | PR #6 merged and deployed; client race and Chromium checks passed | Deployed v0.3.0 |
| Windows stopped-task recovery and restore | Native disposable Task Scheduler script in current PR CI; user confirmed failure restart is absent | Not installed on desktop |
| Markdown/code presentation | PRs #7/#8 merged; merged run 48696337567 passed; approved rollout and public assets verified | Deployed v0.4.0 |
| Files/retrieval, attributable research and isolated computation | v0.5 specification and implementation; independent API/component checks, browser and real-container CI required | In development; not deployed |
| Integrated development lab and multi-user capacity | Follow useful work and measured capacity | Not implemented |

## Previous slice: reliability

See [v0.3 specification](v0.3-reliability.md), [Qwen contribution/evidence](qwen4/v03-health-evidence.md), and [Windows recovery](../deploy/windows/README.md).

The app distinguishes gateway reachability, upstream connection failure, an empty model list, active inference and waiting requests. Probe timeout is3seconds, probe caching is5seconds, and visible browser refresh is5seconds. Activity is read fresh independently of the cached probe. A failed probe cannot identify which desktop/SSH/Ollama part stopped.

Development jobs stay persistent. Waiting chat stays attached to its browser HTTP stream and is cancelled on disconnect; uncertain running development jobs become interrupted on restart. Cancellation does not discard an already committed turn. The list displays submission order; waiting chat can precede coding jobs not yet selected by their worker. No extra inference slot or automatic replay of uncertain generation is introduced.

Local backend/client checks pass. Local Chromium download is blocked by403 and the installed launcher has no browser binary. Windows execution is unavailable locally. Use the exact current PR head's Linux/browser and native Windows CI results. These tests simulate inference or use disposable tasks; desktop installation, real disruption, reboot/login and public release checks remain distinct evidence.

## Delivery and remaining work

1. Complete v0.5 file/search/Python integration, independent review, Chromium and real-container CI. Provision private SearXNG and the narrow Unix-socket runner in the separately reviewed rollout; verify live search/Ollama tool calls before reporting production readiness.
2. Install the reviewed Windows tooling under the task owner's account and verify stopped-task, network and reboot/login recovery. The original stop reason remains unknown.
3. Qwen4's two v0.5 retrieval attempts at requested 65,536 context failed without returning code. Evidence is retained in docs/qwen4/v05-retrieval-attempts.json. v0.5 code is GPT-authored; no Qwen code was applied.


## Settings preserved

Browser chat retains2K–16K context,2K output,40 recent messages and its conservative byte guard. Development jobs default to65536 context and8192 output; requests up to125000 are supported but125000 has not been verified as a live allocation. Changes to these product choices require discussion and measurements. Input is never padded.

Keep FastAPI, SQLite, plain JavaScript, one worker, current authentication and existing Open WebUI. Model routing, hardware and separate user identities remain later decisions.
