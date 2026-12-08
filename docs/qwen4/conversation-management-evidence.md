# Qwen4 conversation management development

The gateway bootstrap is maintained separately in PR #4 and deployed at f7bfce99e51acf6ad2052e1e7ac3e0e336672a5b after exact root-command approval. This branch contains Qwen-authored conversation search, rename and delete work. Exact requests, unmodified responses, metrics, and mechanical-application audits are stored beside this report.

## First proposal

Job3b18e496-8944-487f-9590-d31542e1059b used qwen4:latest, context65536, output budget8192, think:false. Ollama reported observed context65536, verified:true; prompt6997 tokens, output3480 tokens, no truncation. Total313.88s; model loading120.27s; first token144.95s; generation20.62 tokens/s. Metadata identifies the installed model as qwen4exp,56.4B,Q4_K_M; this is runtime metadata rather than independent model-origin verification. No input was padded.

All14 proposed replacements matched exactly once and were applied without manual code edits. An introductory sentence outside JSON was removed for parsing and preserved in the original and application audit. The first proposal passed30 backend checks and failed3 (feature checks11/14). Failures: query length silently truncated; rename and delete returned success without committing SQLite writes. Source review additionally identified selection-title loss when filtered, generic delete confirmation, pending-dialog dismissal races, and hidden/CSS issues.

## Independent checks

The initial13 API checks failed before implementation, as expected for absent features. A literal-backslash case and four browser scenarios were frozen before applying model output. Reviewer corrections later removed unsupported UI assumptions (exact action labels/focus/error wording), synchronized held requests/stale responses, and strengthened existing requirements (search before limit, padded rename validation/response metadata, query persistence). These are recorded separately from model repairs. There are now16 feature API cases and6 feature browser scenarios (the mobile scenario is parametrized across390/412/640/720px), plus existing regression checks. Local browser execution is unavailable because the executable is missing and browser download returns403; GitHub CI will run real Chromium.

## Repair status

Job b7cdb719-0bd0-4b62-bf54-9c368457f13c completed20 exact repairs at verified65536 context (9057 prompt/4456 output tokens,229.49s,21.46 tokens/s). All35 backend checks then passed. Job7ce9ed3e-aab4-4cb7-a680-0ee5dbf90456 supplied4 further exact fixes for chat title initialization and all mobile widths, again at verified65536 (8568 prompt/761 output,56.35s,21.26 tokens/s). No product code was manually rewritten. Release metadata and independent tests are orchestrator-authored.

Final review found a remaining error-state issue: a successful rename/delete followed by a failed history refresh writes the error into a closed dialog. A focused correction and browser verification are pending. This draft is not ready for release.
