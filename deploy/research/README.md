# v0.5 private research services

Source templates only: installation and rollout require separately reviewed VPS commands.
Do not run the generated code in the gateway process or give `crew-ai` Docker-group access.

## Search

Run a dedicated, private SearXNG service; no paid search API or public proxy is required. The current template targets official Granian-based container images. It keeps the configuration read-only, disables the upstream entrypoint's automatic ownership adjustment, runs as the image's non-root `searxng` user, and publishes only 127.0.0.1:8087. No Valkey service is needed with the limiter disabled for this private listener. See the upstream [container documentation](https://docs.searxng.org/admin/installation-docker.html) and [entrypoint](https://github.com/searxng/searxng/blob/master/container/entrypoint.sh); older images may require a different reviewed template. Do not relax the security settings to make an incompatible image start.

### Isolated first-stage deployment (administrator, after explicit approval)

Preflight: confirm the intended VPS, Docker Compose, upstream/network access, available RAM (512 MiB maximum for this container), CPU (one core maximum), disk and idle deployment window. Review the upstream image version/security and confirm the dedicated directory, project label and port do not exist. Do not modify any other service, shared network, proxy, profile database, or Docker daemon configuration. Resolve the reviewed upstream image to a digest rather than deploying an unpinned tag. The following is a proposed first-install command, not an automatic update:

```bash
set -euo pipefail
# Set these to the verified revision and independently reviewed official image.
RELEASE=/opt/crew-ai/current
: "${REVIEWED_SEARXNG_TAG:?Set an official searxng/searxng image reference to review/pull}"
SEARCH_DIR=/opt/crew-ai-search
test "$(id -u)" = 0
test ! -e "$SEARCH_DIR"
test -z "$(ss -H -ltn 'sport = :8087')"
test -z "$(docker ps -aq --filter label=com.docker.compose.project=crew-ai-search)"
docker compose version
docker pull "$REVIEWED_SEARXNG_TAG"
image=$(docker image inspect "$REVIEWED_SEARXNG_TAG" --format '{{index .RepoDigests 0}}')
case "$image" in
  searxng/searxng@sha256:*|docker.io/searxng/searxng@sha256:*|ghcr.io/searxng/searxng@sha256:*) ;;
  *) echo 'Unexpected image origin/digest; stop for review.' >&2; exit 1 ;;
esac
install -d -m 0700 -o root -g root "$SEARCH_DIR"
install -m 0644 "$RELEASE/deploy/research/compose.yml" "$SEARCH_DIR/compose.yml"
install -m 0644 "$RELEASE/deploy/research/settings.yml" "$SEARCH_DIR/settings.yml"
umask 077
printf 'CREW_SEARXNG_IMAGE=%s\nSEARXNG_SECRET=%s\n' "$image" "$(openssl rand -hex 32)" > "$SEARCH_DIR/.env"
compose() {
    env -u CREW_SEARXNG_IMAGE -u SEARXNG_SECRET docker compose \
        -p crew-ai-search --env-file "$SEARCH_DIR/.env" -f "$SEARCH_DIR/compose.yml" "$@"
}
compose config --quiet       # Don't print the interpolated secret.
compose up -d --pull never
compose ps
cid=$(compose ps -q search)
docker inspect --format 'image={{.Image}} user={{.Config.User}} ports={{json .NetworkSettings.Ports}} memory={{.HostConfig.Memory}} cpus={{.HostConfig.NanoCpus}} pids={{.HostConfig.PidsLimit}} privileged={{.HostConfig.Privileged}}' "$cid"
```

This stages the real service at its final unused loopback port without enabling it in either gateway. No application configuration has changed yet. Wait for the local listener to become ready (e.g. up to 60 seconds); then execute the actual release's adapter under the intended gateway's OS identity. Run this from the reviewed release directory, substituting the staged revision if needed:

```bash
cd "$RELEASE"
runuser -u crew-ai-primary -- "$RELEASE/.venv/bin/python" - <<'PY'
import asyncio
from urllib.parse import urlsplit
from web_research import search

query = 'Python 3 documentation datetime timezone UTC'
rows = asyncio.run(search('http://127.0.0.1:8087', query))
usable = [row for row in rows if row['text'].strip() and row['retrieved']]
assert usable, 'No usable search excerpts; investigate upstream failures.'
assert any(urlsplit(row['url']).hostname == 'docs.python.org' for row in usable), 'Expected relevant Python documentation was not returned; inspect actual sources.'
for row in usable:
    print(row['name'], row['url'], row['retrieved'], row['text'][:200])
PY
```

A successful service health check or HTTP 200 without relevant, usable excerpts is insufficient. Upstream search engines can throttle or reject VPS requests. Check only this container's bounded logs and public-query responses; never substitute fixtures. If the adapter smoke fails, leave the gateway environment unchanged and stop only this stack with `compose down`. Keep the image identity and failure details for review.

### Activation and end-to-end acceptance

After staging succeeds and gateway inference is idle, back up the intended profile's private environment file (e.g. `/etc/crew-ai/profiles/primary.env`) preserving root ownership and mode 0600. Edit **only** `CREW_SEARCH_URL=http://127.0.0.1:8087` in that file and restart only the approved idle profile (`systemctl restart crew-ai-profile@primary`). No change to another profile is implicit. For a single-service installation identify its actual environment file and unit first instead. Confirm authenticated `/api/capabilities` reports `search: true`; this proves configuration only, not live results. Ensure project settings grant `web`. In Auto mode submit a public search request with no explicit Web checkbox, and in Manual mode select Web and submit a different public request. Verify actual persisted search receipts (`kind: search`), nonempty `[W#]` evidence cards with valid URLs, timestamps and excerpts, grounded citations in the visible answer, and history reload. In Chat only mode, verify no search executes. These are model/backend checks and cannot be replaced by the adapter-only smoke. If acceptance fails, restore the backed-up environment and restart the affected idle gateway, then stop only the dedicated search stack. Do not prune images/volumes or touch other Docker projects.

In Auto mode the model may select relevant queries for the current request when the project grants web access. In Manual mode Web must be selected; Chat only disables tools. Legacy explicit pre-search sends the message itself. Queries leave the workspace for upstream search engines; the tool must not send private files, keys or unrelated memories. Search excerpts are not full-page retrieval, and citations do not prove a model interpreted them correctly. Returned URLs are never automatically fetched. File excerpts and source snapshots already saved in a conversation remain after deleting the original upload; delete that conversation to remove those snapshots too.

## Python

Build the reviewed `sandbox/Dockerfile` as `crew-ai-python:0.5.0`. Record its image ID; use that immutable local image ID as `CREW_PYTHON_IMAGE` in `/etc/crew-python.env` for production. Build-time package downloads do not imply runtime networking. Each run has no host mounts, network, credentials, Docker socket or persistent working directory. It runs as UID 65532 with a read-only image, no capabilities and no-new-privileges; /work and /tmp are bounded tmpfs. Selected file bytes are fresh copies in `/work/input`, and downloadable files must be placed directly in `/work/output`.

Create a dedicated `crew-python` service account and install the supplied unit. Only that narrow runner service has container-daemon access. Its code/image must be root-owned and immutable to the gateway. The Unix socket is inside /run/crew-python, group crew-ai; no TCP runner port is exposed. Never share the gateway's credentials/environment file with this service. Set `CREW_PYTHON_SOCKET=/run/crew-python/runner.sock` in the gateway environment. Verify socket permissions and an actual computation before reporting live readiness. Docker container isolation shares the host kernel; this is a private single-user execution service, not a multi-tenant hostile-code hosting platform. Abnormal host/process termination requires checking/removing containers labeled `crew.ai.sandbox=true` before reactivation; normal completion/timeout/cancellation remove them automatically. Total selected Python inputs default to 32 MiB (`CREW_PYTHON_INPUT_BYTES`, configure consistently in gateway and runner).

Operational policy: 60 seconds/run (CREW_PYTHON_SECONDS), one concurrent container, 512 MiB RAM, one CPU, 64 processes, 64 MiB working tmpfs; 64 KiB stdout/stderr each; 1 MiB total artifacts, up to 12 direct regular files. Artifact limits and code-side file size bounds prevent unbounded output. Network/package installation is unavailable. Auto mode uses progress-based calls by default; explicitly set CREW_PYTHON_CALLS or CREW_EXECUTION_POLICY=bounded to retain fixed ceilings. Manual mode retains bounded legacy calls. Upload defaults to 20 MiB/file (CREW_UPLOAD_BYTES), extracted text 2 MiB (CREW_EXTRACT_BYTES); fixed PDF parsing has a 20-second wall timeout and bounded memory/CPU. Expose upload/call policy through capabilities/UI. Review settings against measured VPS capacity before rollout. These are execution resources, not changes to model context settings.

## Verification and rollback

CI builds the runner image and checks actual CSV computation, plotting/download bytes, no network/root writes/host credentials/socket, timeout/cancel removal and symlink rejection. Chromium tests use simulated search, Ollama and runner; live SearXNG/Ollama tool support and VPS socket provisioning need separate release checks. Source readiness does not mean production activation.

Before rollout: backup SQLite/config, verify source/dependency/image hashes, idle inference, install required services, check local/public authentication, tools, synthetic upload/retrieval/search/Python/artifact/history, remove synthetic data, and verify rollback to the prior release. New SQLite tables are additive. Never restore an old database over user chats created after deployment. Keep Open WebUI and the desktop tunnel unchanged.
