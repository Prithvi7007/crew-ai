# CREW AI working context

BAI (formerly CREW AI) is a private local-model assistant with a FastAPI gateway, durable Engine V2 LangGraph execution, SQLite persistence, reviewed MCP capabilities, knowledge and authenticated artifact custody. Production runs two isolated profiles sharing the existing local inference provider. The current product and release evidence are documented in docs/bai-v1.0.md and docs/roadmap.md.

## Working agreements

- Build one usable vertical slice at a time. A user must be able to reach a feature in the interface and complete its whole flow.
- Track implementation, automated verification, running UI verification, live Ollama verification, and deployment separately. A green build proves only the checks that ran.
- Keep a feature matrix with evidence and gaps in `docs/roadmap.md`; update it when the implementation changes.
- Use a dedicated private repository, short feature branches, reviewable PRs, and CI. Keep production release approval separate from routine development.
- Identify each release with version, Git revision, and package SHA-256. Show version and revision in the app.
- Before a live release, preserve the running source and SQLite data; verify the target service and rollback path. Keep the existing Open WebUI service available during the transition.
- Use the CREW Development Bridge where it supports this repository. Its root command broker requires review of exact commands; do not invent approval requirements for ordinary local work.
- Do not add arbitrary product limits without discussing them. Document inherited MVP limits and revisit them based on measured hardware behavior.
- Keep personal data, credentials, chat databases, generated files, and company datasets out of Git.
- Prefer the existing simple FastAPI, SQLite, and plain browser client until working behavior demonstrates a need for extra services or frameworks.
- For UI changes, use the supplied UI/UX guidance and verify desktop/mobile behavior in a running browser. For future React code, use the supplied Vercel guidance; the current client has no React dependency.

## Navigation

- `app.py`, `analysis_runs.py`, `engine_v2/`: authenticated API, durable V2 execution, local inference and run state.
- `static/`: browser client and styles.
- `tests/`: API tests and real-browser tests using a simulated Ollama server.
- `scripts/package_release.py`: immutable source package and digest.
- `docs/roadmap.md`: scope, acceptance, evidence, next steps.
- `docs/agents/issue-tracker.md`: task tracking convention.
- `docs/agents/domain.md`: architecture vocabulary.

Start each session by reading this file and checking the current Git branch, pending changes, and milestone evidence. Continue authorized work until the slice is complete or a concrete external blocker remains.

## User-supplied engineering references

- https://github.com/nextlevelbuilder/ui-ux-pro-max-skill
- https://github.com/mattpocock/skills
- https://github.com/vercel-labs/agent-skills
- https://github.com/openai/skills/tree/main/skills/.curated/playwright

Use the relevant guidance for each phase. Keep repository-specific decisions and verification evidence explicit.
