# BAI (formerly CREW AI)

BAI is a private local-model assistant with a FastAPI gateway, durable LangGraph Engine V2, SQLite persistence, reviewed MCP integrations, authenticated artifact custody and a responsive conversation workspace.

[Current product guide](docs/bai-v1.0.md) · [Delivery and acceptance ledger](docs/roadmap.md)

## Run locally

Use Python 3.12 and Node.js; production uses two isolated HTTPS profiles sharing the existing local inference provider.

```sh
make setup
export CREW_AI_USER=crew
export CREW_AI_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export CREW_ENGINE=v2
export OLLAMA_URL=http://127.0.0.1:11434
make run
```

Open http://127.0.0.1:8091. Use a long unique password, keep the service on loopback, and use a private SSH or HTTPS connection remotely. The sample environment file documents configuration; it is not loaded automatically. Existing CREW AI package, service and API names remain compatible with saved data.

## Current product

- **Chat:** Standard and Smart modes, authenticated history, durable turn state, project settings, file selection, cancellation, and honest connection and inference status.
- **Memory and knowledge:** project-scoped conversation continuity, semantic retrieval and editable memory; source-bound file evidence and verified artifact reuse. See [semantic memory](docs/semantic-memory.md) and [private embedding service](deploy/memory-embedding.md).
- **Tools:** model-selected, reviewed native MCP capabilities bound to live schemas and project grants; exact per-operation approval for writes; replay-safe provider receipts and status monitoring. See [native graph skills](docs/native-graph-skills.md), [native MCP skills](docs/native-mcp-skills.md), [operation lifecycle](docs/operation-lifecycle.md) and [private connectors](docs/private-mcp-connectors.md).
- **Files:** provider-reviewed export and asset contracts, structural and checksum validation, project-authorized downloads. See [provider export contracts](docs/provider-export-contracts.md).
- **Tasks and developer jobs:** durable scheduling and explicit retry/resume semantics. Existing developer API supports persistent local coding jobs; see the [development workflow](docs/qwen4-development.md).
- **Research:** authorized private search, offline Python worker, and source-grounded synthesis. See [research deployment](deploy/research/README.md) and [evidence sufficiency](docs/evidence-sufficiency.md).

Standard and Smart use the requested model/mode; neither expands tool permission. Unsupported or uncertain provider outcomes must be shown honestly. A completed response is not proof that a write was delivered. Never automatically replay an uncertain mutation.

## Verify, package, release

```sh
make check
make browser
make package
```

CI verifies backend behavior, deterministic client races, a real browser at desktop/mobile widths, Python sandbox isolation, and native Windows recovery. These checks do not replace isolated qualification with the actual model/provider. The source ZIP contains the full Git revision, version and per-file digests.

Separate development, qualification, merge and deployment. Before deploying, use the [production release procedure](deploy/README.md), [private profiles](deploy/private-profiles.md), [live validation policy](docs/live-validation-policy.md), and [BAI release gates](docs/bai-v1.0.md). Verify both profiles, reviewed bindings, active grants, direct connections, runtime health, served UI assets and rollback. Preserve both chat and graph databases for both profiles. Never commit credentials, user data, provider receipts or generated artifacts.

Historical implementation snapshots, Qwen4 experiment transcripts and prior release plans remain available in [Git history at the pre-consolidation revision](https://github.com/Prithvi7007/crew-ai/tree/0f74d66e243e5df6946d5fa5c28e43c2158f5ff7/docs). Current behavior is documented here and in the current guides rather than in historical changelogs.
