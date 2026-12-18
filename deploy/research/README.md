# v0.5 private research services

Source templates only: installation and rollout require separately reviewed VPS commands.
Do not run the generated code in the gateway process or give `crew-ai` Docker-group access.

## Search

Run the `compose.yml` service from a private directory with the supplied settings file.
Set `CREW_SEARXNG_IMAGE` to the reviewed upstream SearXNG tag/digest; record its resolved image ID in rollout evidence. Set `SEARXNG_SECRET` to a generated private value outside Git. The container publishes only 127.0.0.1:8087. Set `CREW_SEARCH_URL=http://127.0.0.1:8087` in the gateway environment. Enable JSON format as in the settings template. Verify an actual query returns usable excerpts before calling live search ready. Search engines can throttle a VPS; an HTTP 200 with no results is not successful research.

Web search is opt-in for each chat message. Its query is that message, sent through SearXNG to search engines. File bytes and retrieved excerpts are not automatically appended to the query. Search excerpts are not full-page retrieval, and citations do not prove a model interpreted them correctly. Returned URLs are never automatically fetched. File excerpts and source snapshots already saved in a conversation remain after deleting the original upload; delete that conversation to remove those snapshots too.

## Python

Build the reviewed `sandbox/Dockerfile` as `crew-ai-python:0.5.0`. Record its image ID; use that immutable local image ID as `CREW_PYTHON_IMAGE` in `/etc/crew-python.env` for production. Build-time package downloads do not imply runtime networking. Each run has no host mounts, network, credentials, Docker socket or persistent working directory. It runs as UID 65532 with a read-only image, no capabilities and no-new-privileges; /work and /tmp are bounded tmpfs. Selected file bytes are fresh copies in `/work/input`, and downloadable files must be placed directly in `/work/output`.

Create a dedicated `crew-python` service account and install the supplied unit. Only that narrow runner service has container-daemon access. Its code/image must be root-owned and immutable to the gateway. The Unix socket is inside /run/crew-python, group crew-ai; no TCP runner port is exposed. Never share the gateway's credentials/environment file with this service. Set `CREW_PYTHON_SOCKET=/run/crew-python/runner.sock` in the gateway environment. Verify socket permissions and an actual computation before reporting live readiness. Docker container isolation shares the host kernel; this is a private single-user execution service, not a multi-tenant hostile-code hosting platform. Abnormal host/process termination requires checking/removing containers labeled `crew.ai.sandbox=true` before reactivation; normal completion/timeout/cancellation remove them automatically. Total selected Python inputs default to 32 MiB (`CREW_PYTHON_INPUT_BYTES`, configure consistently in gateway and runner).

Operational policy: 60 seconds/run (CREW_PYTHON_SECONDS), one concurrent container, 512 MiB RAM, one CPU, 64 processes, 64 MiB working tmpfs; 64 KiB stdout/stderr each; 1 MiB total artifacts, up to 12 direct regular files. Artifact limits and code-side file size bounds prevent unbounded output. Network/package installation is unavailable. Auto mode uses progress-based calls by default; explicitly set CREW_PYTHON_CALLS or CREW_EXECUTION_POLICY=bounded to retain fixed ceilings. Manual mode retains bounded legacy calls. Upload defaults to 20 MiB/file (CREW_UPLOAD_BYTES), extracted text 2 MiB (CREW_EXTRACT_BYTES); fixed PDF parsing has a 20-second wall timeout and bounded memory/CPU. Expose upload/call policy through capabilities/UI. Review settings against measured VPS capacity before rollout. These are execution resources, not changes to model context settings.

## Verification and rollback

CI builds the runner image and checks actual CSV computation, plotting/download bytes, no network/root writes/host credentials/socket, timeout/cancel removal and symlink rejection. Chromium tests use simulated search, Ollama and runner; live SearXNG/Ollama tool support and VPS socket provisioning need separate release checks. Source readiness does not mean production activation.

Before rollout: backup SQLite/config, verify source/dependency/image hashes, idle inference, install required services, check local/public authentication, tools, synthetic upload/retrieval/search/Python/artifact/history, remove synthetic data, and verify rollback to the prior release. New SQLite tables are additive. Never restore an old database over user chats created after deployment. Keep Open WebUI and the desktop tunnel unchanged.
