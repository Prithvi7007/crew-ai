# Orchestrator corrections after Qwen4

Base:31362a2591cedf5290719e685b3b002fbbf956ca, the exact fourth model proposal. These source changes are human/orchestrator-authored and are not attributed to Qwen4.

- Replace the model's onclick.toString().includes(id) sidebar lookup. A closure string contains item.id source text, not its captured conversation ID. Store an explicit data-conversation-id on each history button and find entries by that value. Use it to remove a committed deletion immediately.
- Update the sidebar title immediately after a committed rename, even if the following history request fails.
- Preserve the committed-operation result in visible status, include the actual refresh error, and explain the existing retry action. Retry connection now awaits a history refresh even if Ollama reconnection fails, since saved history remains available independently of inference.
- Restore a missing closing brace introduced when the model consolidated the mobile media query; both independent reviews caught the malformed rule before the final CI run.
- Remove an unused unicodedata import and restore Python's original equivalent code-point title slice rather than allocating a list.

Product implementation was developed through four real local-model jobs and mechanically applied with49 unique exact replacements. The first output had introductory prose and the fourth used a JSON fence; both wrappers were removed only for parsing and preserved in untouched originals. Tests, review feedback, release metadata, documentation, these finishing corrections and CI orchestration were authored independently.

## Follow-up after PR #4 merged

Reopening PR #5 against main reran CI; run48073651666 exposed a timing race in the rename refresh-recovery browser scenario. A debounced search or an older failed search could overwrite a committed mutation's visible outcome. Four deterministic UI-handler reproductions failed on the prior client in under a second; clearing the queued debounce fixed two, and discarding superseded request failures fixed the other two. Fresh input now invalidates older requests immediately.

Two additional controlled late-selection reproductions showed that capturing a mutation target only on submission could act on a different chat than the named dialog. The dialog now captures its conversation ID when opened. All six controlled races passed after these orchestrator-authored corrections. The original browser assertions were retained. These tests execute the real client in a small VM with controlled fetch/timers; they supplement real Chromium, not replace it.
