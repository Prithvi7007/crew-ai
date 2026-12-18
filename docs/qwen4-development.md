# Qwen4 development workflow

Use Qwen4 to implement real CREW AI changes in feature branches. Supply relevant committed files and acceptance criteria; retrieve the original proposal, apply only mechanically validated edits, and run independent API/browser checks. The gateway never executes generated code. Record job ID, prompt hash, model settings, original output, and test results; distinguish Qwen-authored edits from subsequent corrections.

All development routes use existing authentication/origin checks: GET `/api/dev/capabilities`; POST `/api/dev/model-info` with model; POST `/api/dev/tasks`; GET `/api/dev/tasks/{id}`; POST `/api/dev/tasks/{id}/cancel`.

Task fields: request_id, content, model (default qwen4:latest), context (defaults to the provider/operator ceiling, reduced to verified runtime when omitted; maximum 262,144 for Betelgeuse and 125,000 for Ollama), output_tokens (defaults to available capacity, up to half the request context; explicit values below context), think (default false). Same key/settings reuse a job; changed settings with that key return 409. No input padding is added.

Check the installed model's declared limit before queuing and again before generation. Metrics distinguish requested context from allocated context reported by Ollama /api/ps, plus actual prompt tokens when available. A reported allocation below the request fails the job; missing allocation metadata is explicitly unverified. A model's declared limit does not establish enough desktop memory. Never silently shrink the requested window.

The legacy chat UI/API retain their previous 16K/2K limits. Plugin development jobs bypass that path and use larger selected budgets. The same inference lock serializes UI chat and coding jobs. Jobs persist in a separate additive SQLite table. Completed results survive restart; uncertain running jobs become interrupted, queued jobs stay queued. Cancellation closes inference and releases the lock. Development requests keep the model warm for 15 minutes without changing desktop daemon settings.

MCP calls only enqueue/poll, avoiding full-generation request timeouts. There is no new generation deadline: jobs end on completion/error, cancellation, or service restart. Run the existing single worker.

First real slice after deployment: verify Qwen4 metadata, use 65,536 context, and implement conversation search/rename/delete through authenticated endpoints and the existing desktop/mobile UI. Require structured exact-match edits rather than hand-written Git hunk counts. Keep independent acceptance tests separate. Do not merge/deploy that feature without review and release approval.

Local mocked checks cover 65,536/125,000 forwarding, allocated-context/prompt metrics, fast enqueue, idempotency, cancellation, recovery, authentication, incomplete output and mismatched allocation. Live Qwen4 allocation and the actual feature remain unverified until deployment.

Primary references: https://docs.ollama.com/api/ps and https://docs.ollama.com/context-length.
