# Deferred memory capture (v0.9 phase 5)

New graph turns in automatic memory mode atomically commit the user message, answer, evidence, and a small SQLite capture job. The job references the original messages; it does not duplicate the user's content. Explicit remember requests, legacy API execution, and old frozen graph plans retain synchronous capture.

A lifespan-managed worker only attempts capture after an idle grace interval, shares the existing inference lock, and checks for queued/running chat, analysis and developer work. If a new interactive request appears during read-only extraction, it cancels and requeues that extraction before releasing the lock. Extraction times out after 30 seconds. Provider-side cancellation latency is not guaranteed. Startup requeues interrupted read-only jobs; memory writes and terminal status share a transaction. No Python/tool replay is introduced.

Capture rechecks project ownership, source message and current memory mode/revision before saving grounded quotes. Edits, deletions and mode changes invalidate old jobs; clearing empty memory also advances the epoch. Since automatic writes advance the same conservative memory epoch, older queued jobs may be skipped after another capture updates memory. Source deletion cascades to jobs. Conversation/run evidence records queued/completed/skipped/failed capture state; a completed response does not depend on extraction success.

Conversation summary generation remains on the input path. This change does not add another GPU slot, guarantee zero latency when a capture is already running, or benchmark actual model performance.

The chat UI renders a pending capture indicator immediately and refreshes only the scoped memory report through an authenticated read endpoint. Polling stops when the capture is terminal or the rendered message is detached; hidden tabs defer polling. The answer and send button remain available while extraction is pending.
