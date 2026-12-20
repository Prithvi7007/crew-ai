# Engine V2 Phase 6: isolated acceptance before activation

Baseline: merged PR #73, commit 237ee520e1890b33cf309b7a73e2ec92a4b65fee. V1 remains default. No production deployments, service changes, real mutations, or credentials. Candidate source must be taken from an exact committed git tree into a fresh dedicated directory; install the V2 requirements into a new venv, never change the live venv. The standalone acceptance harness clears inherited application/connector credentials; its fresh SQLite database and synthetic connector prevent access to real user data or mutations.

## Gates
1. Install combined pinned runtime and test dependencies; pip check; full V2 tests with SDK and LangGraph together (no skip due to missing dependencies).
2. Run deterministic full-runtime acceptance through FastAPI, project grants, native model/tool dispatch, real SQLite run approval and graph checkpoint across lifespan/saver restart, exact mutation approval, rejection, lost acknowledgement and retry blocking. All mutations are synthetic.
3. Explicitly opt into the already-running private loopback Qwen/Betelgeuse backend with synthetic test prompts. Verify actual plain response, model-selected fixture read with a random code not in the prompt, exact approval and post-approval dispatch. Do not start/reload the model or modify production. This shares GPU capacity briefly; only execute after the operator approves the exact staging command.
4. SDK connector contract tests use the official SDK against mocked HTTP; real external connectors are a separate read-only gate and should never be invoked with production credentials without explicit scope. Managed/legacy relay and custom plugin compatibility are not proven by synthetic acceptance.
5. Browser real render/interaction requires a Chromium-capable isolated environment; syntax, asset HTTP and prior DOM tests are not browser evidence.
6. Document measured output and unresolved blockers. Production activation requires a separate approval and rollout/rollback procedure; merge alone does not activate V2.
