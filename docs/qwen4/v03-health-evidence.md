# Qwen4 contribution to v0.3 connection health

Qwen4 implemented the real `connection_health.py` module from the production interface and acceptance requirements. The rest of this slice (HTTP integration, shared inference activity/cancellation, browser panel, Windows tooling, tests and CI) is orchestrator-authored. No generated code was executed on the production host.

| Job | Purpose | Prompt/output tokens | Wall time | Observed context | Applied |
|---|---|---|---|---|---|
| `0a1cdc41-0a80-4759-bb5b-b4e550fd947a` | Initial module |582/994|51.19s|65536|Full module, after removing only its JSON fence |
| `c5f80452-86ee-4d6c-b757-661c958a41e2` | Repair feedback |1152/370|20.70s|65536|Rejected atomically: one exact replacement did not match source indentation |
| `bd607ac6-f34f-4ee3-8de8-48e26da9725c` | Reissue valid repairs |1097/249|15.59s|65536|One exact schema-validation replacement |

Each job used `qwen4-64k:latest`, think:false, no input padding, and completed normally without truncation. Immutable original outputs/settings/metrics/prompt hashes are in the three adjacent JSON files. The gateway retains the original submitted prompt under its persistent task ID. No claim is made that125000 was allocated.

Independent public-interface tests were written first and initially failed because the module did not exist. The untouched first proposal passed7 of13 tests; six failures exposed two defects: malformed model entries were skipped instead of rejecting the response, and successful snapshots reported a stale last-success timestamp. The accepted model repair corrected schema validation, resulting in11/13 passing. It omitted the timestamp repair. The orchestrator then stamped the successful timestamp in the central snapshot path and removed two unused local variables; all13 checks passed. Generated code and these manual corrections remain distinguishable in this record.

The new backend checks exercise authenticated health, safe activity summaries, persistent development cancellation, queued/active chat cancellation and slot reuse. Client race checks cover stale health responses and preservation of draft, selection, search and prior mutation feedback. Browser and native Windows execution evidence belongs to this PR's exact CI head, not these local probe results.

Independent review corrected startup/retry empty-model labeling and failure-attempt logging. Additional tests reproduced a cancellation leak when HTTP delivery was blocked: emitting a terminal cancellation before releasing the inference slot could leave it occupied. Terminal paths now release ownership before delivery, and the response explicitly closes its generator under cancellation. Queued and generating slow-reader cases are checked. A newer unsent composer draft is preserved on a failed/cancelled request. The first CI run found a missing shared browser fixture import and invalid disabled-restart XML during Windows restoration; both are corrected in the follow-up, with actual scheduled watchdog execution added to native acceptance.
