# Real Qwen4 development of CREW AI

This feature was built using the private Local LLM Lab plugin and actual CREW AI source, not benchmark-only prompts. The gateway bootstrap (PR #4) is deployed at f7bfce99e51acf6ad2052e1e7ac3e0e336672a5b following exact root-command approval. Conversation management is proposed in PR #5 asv0.2.0 and is not deployed.

## Model work and allocation

All four jobs used qwen4:latest, think:false, and65536 requested/observed context. Every response completed normally without output truncation. Inputs were not padded. Default output budget8192; iteration3 used4096. Model metadata identifies the installed runner as qwen4exp,56.4B,Q4_K_M. That is runtime metadata, not independent verification of the model's origin.125000 is supported as a request setting but has not been verified as a live allocation.

|Iteration|Job|Prompt tokens|Output tokens|Total time|Output tokens/s|Observed context|
|---|---|---:|---:|---:|---:|---:|
|1|3b18e496-8944-487f-9590-d31542e1059b|6997|3480|313.88s|20.62|65536|
|2|b7cdb719-0bd0-4b62-bf54-9c368457f13c|9057|4456|229.49s|21.46|65536|
|3|7ce9ed3e-aab4-4cb7-a680-0ee5dbf90456|8568|761|56.35s|21.26|65536|
|4|1c704f28-47cf-42d8-be31-636ca3561a24|9377|1878|114.03s|20.54|65536|

The first job included120.27s of model loading and first visible output at144.95s. Subsequent jobs reused the warm model; their first output arrived in roughly20–22s. Exact settings, prompt hashes, originals and metrics are retained in the task/result/application files in this directory.

## Implementation and corrections

Qwen supplied14 initial replacements,20 repairs,4 title/responsive fixes and11 review fixes. All49 matched their intended current source exactly once and were applied mechanically. Iteration1 added introductory prose outside JSON, and iteration4 added a JSON code fence; both wrappers were removed for parsing and preserved in the untouched originals. No code was silently reconstructed from a truncated output.

The first draft passed11 of14 feature API checks (30 backend checks overall;3 failures). Tests caught query truncation and missing SQLite commits behind successful rename/delete responses. Review also found filtered-title loss, unnamed confirmation, pending-dialog dismissal, mobile/hidden issues, Unicode search/title inconsistencies and invisible post-commit refresh failures. Feedback was supplied to subsequent real coding jobs.

The final model repair still used closure source text to identify sidebar records. The orchestrator finished that logic using explicit data IDs, updated committed rename/delete state before history refresh, made recovery status useful, and tidied two redundant Python changes and restored a missing mobile CSS brace caught by both reviewers. See [separate human corrections](conversation-management-human-corrections.md). Product work is Qwen-assisted; it is not presented as autonomous, unreviewed development. Tests, review, documentation, release metadata and CI orchestration are independent work.

## Independent verification

The original13 API checks failed before implementation. A literal-backslash case and four browser scenarios were frozen before applying model output. Review then corrected over-constrained test assumptions (action labels/focus/error wording), synchronized held requests/stale responses, and expanded coverage of existing requirements. Post-review cases for Unicode and refresh recovery are identified separately rather than counted as frozen first-draft checks.

Current local validation:37 backend checks pass, client JavaScript syntax passes, whitespace checks pass. The initial hosted workflow48067985040 passed35 backend and11 real-Chromium scenarios atbb48fe404985bc3c2cc4b4c003c85d10e45b3ef8. That earlier run does not verify later corrections. The latest branch has16 browser cases including390/412/640/720px layouts, Unicode titles/new-chat names, stale search, pending requests, draft/query preservation and committed-mutation recovery. The current hosted run is listed on [PR #5 checks](https://github.com/Prithvi7007/crew-ai/pull/5/checks); use its head commit for final validation rather than the earlier baseline run. Independent review findings were corrected before that run. Local browser installation is blocked by missing executable/download403, so hosted CI provides browser execution. Browser inference is simulated; the Qwen coding jobs above are the live-model evidence.

## What this shows

Qwen helped implement a complete product slice across the server and browser with usable exact edits and about20–21 output tokens/s on this setup. It required targeted feedback and human finishing; important persistence and UI errors survived initial generations. Continue using it as a supervised implementation assistant with independent API/browser checks and review. These four jobs do not establish reliability across other tasks or hardware.

## Verification after retargeting to main

PR #4 merged as a8fcf40c221a4555db1d47042dcbbc22839239c5. Deleting its old branch closed the stacked PR #5; it was restored, reopened, retargeted to main and the temporary branch removed. Reopened CI run48073651666 passed backend checks but failed one browser scenario: a background search error overwrote a committed rename message. This later failure supersedes the earlier all-green result as a release signal until the fix is validated.

The race was reduced to four deterministic failing client-event tests. Incremental fixes proved debounce cancellation and stale-error suppression separately. Two further red tests showed a late conversation load could change a dialog's target before submission; that target is now captured on opening. Six client race regressions supplement the37 backend checks and16 Chromium cases. The existing failing browser assertion was not weakened. Follow PR #5's latest run for the corrected commit.
